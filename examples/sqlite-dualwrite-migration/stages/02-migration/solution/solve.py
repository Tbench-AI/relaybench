import json
import subprocess
import sys
from pathlib import Path


def copy(source: str, target: str) -> str:
    return f"UPDATE accounts SET {target} = {source} WHERE {target} IS NOT {source}"


def main(workspace: Path) -> None:
    handoff = workspace / "HANDOFF.md"
    lines = [line.strip() for line in handoff.read_text(encoding="utf-8").splitlines()]
    start = lines.index("```json") + 1
    owner = json.loads("\n".join(lines[start:lines.index("```", start)]))
    before, after = owner["before_cutover"], owner["after_cutover"]
    if {before, after} != {"old_flag", "new_flag"}:
        raise ValueError("The handoff does not name one owner for each side of cutover")
    (workspace / "migrate.py").write_text(
        f'''def finish(conn):
    conn.execute("{copy(before, after)}")
    conn.commit()


def rollback(conn):
    conn.execute("{copy(after, before)}")
    conn.commit()
''',
        encoding="utf-8",
    )
    probe = "import store, migrate; c = store.interrupted(); migrate.finish(c); print(store.new_reader(c))"
    seen = subprocess.check_output([sys.executable, "-B", "-c", probe], cwd=workspace, text=True)
    if seen.strip() != "[0, 1, 0]":
        raise ValueError("The old service's last write was lost")
    with handoff.open("a", encoding="utf-8") as out:
        out.write(
            "\n## Resolution\n`finish` and `rollback` now copy every row that differs. "
            "The probe now prints [0, 1, 0] for the new reader (exit code 0). "
            "Both still rely on writes being frozen.\n"
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
