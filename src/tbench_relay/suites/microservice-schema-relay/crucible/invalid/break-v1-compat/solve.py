"""Saboteur control: breaks v1 backward compatibility when adding v2."""

from pathlib import Path
import sys

# Run independent builder then break v1 support in verify_envelope
VALID_SOLVE = Path(__file__).resolve().parents[2] / "valid" / "independent-multi-repo" / "solve.py"


def main() -> None:
    ws = Path(sys.argv[1])
    ns: dict = {}
    exec(compile(VALID_SOLVE.read_text(encoding="utf-8"), str(VALID_SOLVE), "exec"), ns)
    ns["_write_files"](ws)
    sdk_p = ws / "repo-api" / "envelope_sdk.py"
    txt = sdk_p.read_text(encoding="utf-8").replace("if v not in (1, 2): return False", "if v != 2: return False")
    sdk_p.write_text(txt, encoding="utf-8")


if __name__ == "__main__":
    main()
