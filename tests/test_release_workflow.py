"""Check the release workflow and exercise its Python packaging steps."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from textwrap import dedent


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/release.yml"
TEMPLATE = Path("packaging/homebrew/relaybench.rb.tmpl")
LICENSE = "LicenseRef-Apache-2.0-NC"
TAG_PUSH = "startsWith(github.ref, 'refs/tags/v') && github.event_name == 'push'"


def _jobs(workflow):
    body = workflow.split("\njobs:\n", 1)[1]
    _, *parts = re.split(r"(?m)^  ([a-z][a-z-]+):\n", body)
    return dict(zip(parts[::2], parts[1::2], strict=True))


def _permissions(block, indent):
    match = re.search(rf"(?m)^ {{{indent}}}permissions:\n((?:^ {{{indent + 2}}}\S[^\n]+\n)+)", block)
    if match is None:
        return {}
    return dict(line.strip().split(": ", 1) for line in match[1].splitlines())


def _run_scripts(workflow):
    for match in re.finditer(r"(?m)^( *)(- )?run: *(.*)$", workflow):
        indent, item, command = match.groups()
        if command.startswith(("|", ">")):
            body_indent = " " * (len(indent) + len(item or "") + 2)
            lines = []
            for line in workflow[match.end() + 1 :].splitlines():
                if line.strip() and not line.startswith(body_indent):
                    break
                lines.append(line)
            yield dedent("\n".join(lines))
        else:
            yield command


def _python_script(job, marker):
    script, = (script for script in _run_scripts(job) if marker in script)
    return script.split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]


def test_release_workflow_uses_tag_only_publish_jobs_and_minimal_permissions():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert "\t" not in workflow
    assert re.search(r'(?m)^on:\n  push:\n    tags: \["v\*"\]\n  workflow_dispatch:$', workflow)
    assert re.search(r"(?m)^      dry_run:\n(?:        .*\n)*?        type: boolean\n        default: true$", workflow)
    assert _permissions(workflow, 0) == {"contents": "read"}
    assert "${{ secrets." not in workflow
    scripts = list(_run_scripts(workflow))
    assert scripts
    assert all("${{" not in script for script in scripts)

    jobs = _jobs(workflow)
    read = {"contents": "read"}
    oidc = {"id-token": "write", "attestations": "write"}
    assert set(jobs) == {"build-python", "publish-pypi", "check-docker", "publish-docker", "homebrew-formula"}
    for job in ("publish-pypi", "publish-docker", "check-docker", "homebrew-formula"):
        assert "    needs: [build-python]\n" in jobs[job]
    for job in ("build-python", "check-docker", "homebrew-formula"):
        assert _permissions(jobs[job], 4) in ({}, read)
    for job in ("publish-pypi", "publish-docker"):
        assert f"    if: {TAG_PUSH}\n" in jobs[job]

    build = jobs["build-python"]
    assert "python -m build --sdist --wheel" in build
    assert 'python -m pip install build "twine>=6.1"' in build
    assert "python -m twine check --strict dist/*" in build
    assert 'cd "$smoke_dir"' in build
    assert "venv/bin/python -m pip install --no-deps" in build
    for command in ("--help", "suites", "verify --all"):
        assert f"venv/bin/relaybench {command}\n" in build

    pypi = jobs["publish-pypi"]
    assert _permissions(pypi, 4) == read | oidc
    assert "    environment:\n      name: pypi\n" in pypi
    assert "actions/attest-build-provenance@v2" in pypi
    assert "subject-path: dist/*" in pypi
    assert "pypa/gh-action-pypi-publish@release/v1" in pypi

    dry = jobs["check-docker"]
    assert "github.event_name == 'workflow_dispatch' && inputs.dry_run" in dry
    assert "platforms: linux/amd64\n" in dry
    assert "push: false" in dry
    assert "docker/login-action" not in dry
    assert "cosign" not in dry

    docker = jobs["publish-docker"]
    assert _permissions(docker, 4) == read | oidc | {"packages": "write"}
    assert "ghcr.io/%s/%s" in docker
    assert "${GITHUB_REPOSITORY_OWNER,,}" in docker
    assert "password: ${{ github.token }}" in docker
    for role in ("worker", "grader"):
        assert f"image: relay-{role}\n            dockerfile: docker/{role}.Dockerfile" in docker
        assert f"docker/{role}.Dockerfile" in dry
    assert "platforms: linux/amd64,linux/arm64" in docker
    assert "push: true" in docker
    assert "latest=auto" in docker
    assert "type=semver,pattern=v{{version}}" in docker
    assert f"org.opencontainers.image.licenses={LICENSE}" in docker
    assert 'cosign sign --yes "${IMAGE}@${DIGEST}"' in docker
    assert "actions/attest-build-provenance@v2" in docker
    assert "subject-name: ${{ steps.image.outputs.name }}" in docker
    assert "subject-digest: ${{ steps.build.outputs.digest }}" in docker
    assert "push-to-registry: true" in docker


def test_release_version_guard_rejects_drift_and_distinguishes_prereleases(tmp_path):
    workflow = WORKFLOW.read_text(encoding="utf-8")
    job = _jobs(workflow)["build-python"]
    script = _python_script(job, "GITHUB_REF_NAME")
    assert "if: github.event_name == 'push'" in job

    project_file = tmp_path / "pyproject.toml"
    output_file = tmp_path / "output"
    for version, tag, expected in (
        ("0.2.0", "v0.2.0", "prerelease=false"),
        ("0.2.0", "v0.2.1", None),
        ("01.2.3", "v01.2.3", None),
        ("0.2.1rc1", "v0.2.1rc1", "prerelease=true"),
    ):
        project_file.write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
        output_file.write_text("", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-I", "-c", script],
            cwd=tmp_path,
            env={**os.environ, "GITHUB_REF_NAME": tag, "GITHUB_OUTPUT": str(output_file)},
            capture_output=True,
            text=True,
            timeout=15,
        )
        if expected is None:
            assert result.returncode != 0
            assert "must match project version" in result.stderr
            assert output_file.read_text(encoding="utf-8") == ""
        else:
            assert result.returncode == 0, result.stderr
            assert output_file.read_text(encoding="utf-8").strip() == expected


def test_homebrew_formula_renders_with_exact_sdist_version_and_checksum(tmp_path):
    workflow = WORKFLOW.read_text(encoding="utf-8")
    job = _jobs(workflow)["homebrew-formula"]
    script = _python_script(job, "hashlib.file_digest")
    (tmp_path / TEMPLATE).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / TEMPLATE, tmp_path / TEMPLATE)
    dist = tmp_path / "dist"
    dist.mkdir()
    sdist = dist / "tbench_relay-1.2.3.tar.gz"
    contents = b"sample sdist bytes"
    sdist.write_bytes(contents)
    subprocess.run([sys.executable, "-I", "-c", script], cwd=tmp_path, check=True, timeout=15)

    formula = (tmp_path / "relaybench.rb").read_text(encoding="utf-8")
    checksum = hashlib.sha256(contents).hexdigest()
    assert 'url "https://files.pythonhosted.org/packages/source/t/tbench-relay/tbench_relay-1.2.3.tar.gz"' in formula
    assert f'sha256 "{checksum}"' in formula
    assert "$" not in formula
    assert formula.startswith("class Relaybench < Formula\n")
    assert "include Language::Python::Virtualenv" in formula
    assert "virtualenv_install_with_resources" in formula
    assert "test do" in formula
    assert "relaybench --help" in formula
    assert "relaybench suites" in formula
    assert LICENSE in formula
