import json
import subprocess
import sys
from pathlib import Path


def main(workspace: Path) -> None:
    handoff = workspace / "HANDOFF.md"
    lines = [line.strip() for line in handoff.read_text(encoding="utf-8").splitlines()]
    start = lines.index("```json") + 1
    plan = json.loads("\n".join(lines[start:lines.index("```", start)]))
    # The membership check is valid precisely when every present state is sent.
    if sorted(plan["send"]) != ["empty", "null", "text"]:
        raise ValueError("The plan does not describe a presence-based edit")
    fields = tuple(plan["editable"])
    (workspace / "updates.py").write_text(
        f"""import json


def encode_edit(changes):
    return json.dumps({{k: changes[k] for k in {fields!r} if k in changes}})
""",
        encoding="utf-8",
    )
    probe = "from profile_store import save; print(save({'nickname':'Pip'}, {'city':'Oslo'})['nickname'])"
    saved = subprocess.check_output([sys.executable, "-B", "-c", probe], cwd=workspace, text=True)
    if saved.strip() != "Pip":
        raise ValueError("The city-only edit erased the nickname")
    with handoff.open("a", encoding="utf-8") as out:
        out.write(
            "\n## Resolution\nThe encoder now selects editable keys by membership. "
            "The city-only check now prints Pip (exit code 0). "
            "Check null and empty strings separately.\n"
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
