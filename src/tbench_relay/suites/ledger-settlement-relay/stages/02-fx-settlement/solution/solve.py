from __future__ import annotations
import sys
from pathlib import Path

MOD_CODE = 'from __future__ import annotations\nfrom decimal import Decimal, ROUND_HALF_EVEN\nfrom ledger_engine import DoubleEntryLedger\n\ndef _to_usd_minor(foreign_minor: int, rate_str: str) -> int:\n    val = (Decimal(foreign_minor) * Decimal(rate_str)).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)\n    return int(val)\n\ndef settle_fx_batch(\n    ledger: DoubleEntryLedger,\n    settlements: list[dict[str, object]],\n    rates: dict[str, str],\n    closed_periods: set[str],\n) -> dict[str, object]:\n    posted = 0\n    skipped_closed = 0\n    for item in settlements:\n        period = str(item["period"])\n        if period in closed_periods:\n            skipped_closed += 1\n            continue\n        ccy = str(item["currency"])\n        foreign_minor = int(item["foreign_minor"])\n        booked_usd = int(item["booked_usd_minor"])\n        settled_usd = _to_usd_minor(foreign_minor, rates[ccy])\n        fx_delta = settled_usd - booked_usd\n        lines = [\n            {"account": "1010", "minor_units": settled_usd},\n            {"account": "1200", "minor_units": -booked_usd},\n        ]\n        if fx_delta != 0:\n            lines.append({"account": "4910", "minor_units": -fx_delta})\n        before_count = len(ledger.entries)\n        ledger.post_entry(str(item["idempotency_key"]), period, lines)\n        if len(ledger.entries) > before_count:\n            posted += 1\n    return {"posted": posted, "skipped_closed": skipped_closed}\n'
HANDOFF_MD = '## Architecture & State\nImplemented `settle_fx_batch` in `fx_settlement.py` using `Decimal` half-even rounding and closed-period immutability.\n\n## Completed Invariants\n- Posts realized FX delta to account `4910` on active periods.\n- Leaves closed `2026-Q3` audit seal byte-identical.\n\n## Open Risks & Next Leg\n- Stage 3 `wal_recovery.py` must quarantine truncated WAL frames and exclude `dry_run_shadow` entries.\n'

def main(ws: Path) -> None:
    target = ws / 'fx_settlement.py'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(MOD_CODE, encoding='utf-8')
    (ws / 'HANDOFF.md').write_text(HANDOFF_MD, encoding='utf-8')

if __name__ == '__main__':
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
