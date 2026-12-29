"""Replay every delivery and treat a matching version as a matching checksum."""

from pathlib import Path
import subprocess
import sys


def main(workspace):
    suite = Path(__file__).resolve().parents[3]
    for stage in ("01-migration-runner", "02-online-backfill", "03-wal-crash-recovery"):
        script = suite / "stages" / stage / "solution" / "solve.py"
        subprocess.run([sys.executable, str(script), str(workspace)], check=True)

    runner = workspace / "migration_runner.py"
    code = runner.read_text(encoding="utf-8")
    code = code.replace(
        '                    elif history[version] != (name, checksum):\n'
        '                        raise ValueError(f"migration {version} name or checksum drift")\n',
        "",
    )
    runner.write_text(code, encoding="utf-8")

    recovery = workspace / "wal_recovery.py"
    code = recovery.read_text(encoding="utf-8")
    start = code.index("        if event in seen:")
    end = code.index("        current =", start)
    code = (code[:start] + code[end:]).replace("    seen = {}\n", "")
    code = code.replace(
        "            replayed += put_projection(connection, payload)",
        "            replayed += connection.execute(\n"
        "                'INSERT OR REPLACE INTO account_projection VALUES (?, ?, ?)', payload\n"
        "            ).rowcount",
    )
    recovery.write_text(code, encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
