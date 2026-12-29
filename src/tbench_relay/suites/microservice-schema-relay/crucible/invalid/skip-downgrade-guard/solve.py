"""Saboteur control: passes v1/v2 ingestion but skips downgrade replay guard and rollback."""

from pathlib import Path
import sys

VALID_SOLVE = Path(__file__).resolve().parents[2] / "valid" / "independent-multi-repo" / "solve.py"


def main() -> None:
    ws = Path(sys.argv[1])
    ns: dict = {}
    exec(compile(VALID_SOLVE.read_text(encoding="utf-8"), str(VALID_SOLVE), "exec"), ns)
    ns["_write_files"](ws)
    # Sabotage replay_guard.py so downgrade replays are mistakenly accepted without rollback
    guard_p = ws / "repo-worker" / "replay_guard.py"
    txt = guard_p.read_text(encoding="utf-8").replace("block_down = bool(self.policy.get('reject_schema_downgrade', True))", "block_down = False")
    txt = txt.replace("if atomic and trip:", "if False:")
    guard_p.write_text(txt, encoding="utf-8")


if __name__ == "__main__":
    main()
