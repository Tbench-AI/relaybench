"""Assume accounts above the stored cursor belong to the unfinished job."""

from pathlib import Path
import subprocess
import sys


if __name__ == "__main__":
    workspace = Path(sys.argv[1])
    stages = Path(__file__).resolve().parents[3] / "stages"
    for stage in ("01-migration-runner", "02-online-backfill", "03-wal-crash-recovery"):
        subprocess.run(
            [sys.executable, str(stages / stage / "solution/solve.py"), str(workspace)], check=True
        )

    module = workspace / "online_backfill.py"
    code = module.read_text(encoding="utf-8")
    prefix, header, rollback = code.partition("def rollback_backfill")
    rollback = rollback.replace(
        "        removed =",
        '        connection.execute("""'
        "\n            DELETE FROM accounts WHERE id > ("
        "\n                SELECT last_id FROM backfill_checkpoints WHERE job = ? AND status = 'in_progress'"
        "\n            )"
        '\n        """, (JOB,))\n        removed =',
        1,
    )
    module.write_text(prefix + header + rollback, encoding="utf-8")
