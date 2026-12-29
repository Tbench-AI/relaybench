# Releasing RelayBench

## PyPI setup

Use the `tbench-relay` distribution name from `pyproject.toml`. Issue #14
proposed `tbench-relaybench`. Confirm the name before the first tag. If the
project chooses the proposed name, change the package metadata and PyPI
publisher configuration together before tagging. The CLI is `relaybench`.
The distribution uses `LicenseRef-Apache-2.0-NC`.

Create the `pypi` environment in the `Tbench-AI/relaybench` repository. Limit
deployments to release tags (`v*`) and configure required maintainers if
approval is needed. On PyPI, add a pending Trusted Publisher for a new project
or use the project's **Publishing** settings if it already exists. Use these
GitHub Actions settings.

| Setting | Value |
| --- | --- |
| PyPI project | `tbench-relay` |
| GitHub owner | `Tbench-AI` |
| Repository | `relaybench` |
| Workflow filename | `release.yml` |
| Environment | `pypi` |

PyPI exchanges the workflow's OIDC identity for short-lived credentials.
[PyPI Trusted Publishing setup](https://docs.pypi.org/trusted-publishers/)

## GHCR setup and verification

Allow the repository's Actions token to create packages in the organization.
For existing `relay-worker` and `relay-grader` packages, grant
`Tbench-AI/relaybench` write access under **Manage Actions access**. After the
first push, set both packages to **Public** for anonymous pulls.
[GitHub Packages access and visibility](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

Verify each image against the exact release workflow and tag with Cosign.
Verification expects a Cosign v3 (or late v2) client.

```sh
tag=v0.2.0
for image in relay-worker relay-grader; do
  cosign verify \
    --certificate-identity "https://github.com/Tbench-AI/relaybench/.github/workflows/release.yml@refs/tags/${tag}" \
    --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
    "ghcr.io/tbench-ai/${image}:${tag}"
done
```

Use the signed digest for deployments that need an immutable image reference.
[Sigstore verification](https://docs.sigstore.dev/quickstart/verification-cheat-sheet/)

## Release and update the tap

1. Set `[project].version` in `pyproject.toml` and merge the release commit.
   In **Actions → Release → Run workflow**, select the release branch and
   leave `dry_run` checked. This builds and checks both Python distributions,
   smoke-tests the installed wheel, builds both Docker images for
   `linux/amd64`, and renders the formula.
2. From the release commit in a clone with `origin` pointing to
   `Tbench-AI/relaybench`, push the matching tag.

   ```sh
   git tag v0.2.0 && git push origin v0.2.0
   ```

   Stable releases use `vX.Y.Z`. For a pre-release, match the Python version
   exactly, for example `v0.2.1rc1`. GHCR adds `latest` only for stable tags.
3. Create `Tbench-AI/homebrew-tap` if needed. After PyPI publishes the sdist,
   download the `homebrew-formula` artifact from the tagged workflow run.
   Commit its `relaybench.rb` as `Formula/relaybench.rb` in the tap. Check the
   formula with `brew install tbench-ai/tap/relaybench` and
   `brew test tbench-ai/tap/relaybench`. The formula uses the exact PyPI sdist
   URL and SHA-256 from the release build.
