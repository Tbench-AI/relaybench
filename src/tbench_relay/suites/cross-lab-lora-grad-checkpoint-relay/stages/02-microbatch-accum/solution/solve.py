from __future__ import annotations
import sys
from pathlib import Path

MOD_CODE = 'from __future__ import annotations\nimport math\nfrom lora_autograd import LoRALinear\n\ndef _softmax_ce(logits: list[float], target: int) -> tuple[float, list[float]]:\n    m = max(logits)\n    exps = [math.exp(z - m) for z in logits]\n    s = sum(exps)\n    probs = [e / s for e in exps]\n    lse = m + math.log(s)\n    loss = -(logits[target] - lse)\n    grad_logits = [probs[i] - (1.0 if i == target else 0.0) for i in range(len(logits))]\n    return loss, grad_logits\n\ndef accumulate_token_weighted_grads(\n    layer: LoRALinear,\n    microbatches: list[dict[str, object]],\n    ignore_index: int = -100,\n) -> dict[str, object]:\n    in_d = len(layer.a[0])\n    out_d = len(layer.b)\n    r_d = layer.rank\n    sum_ga = [[0.0] * in_d for _ in range(r_d)]\n    sum_gb = [[0.0] * r_d for _ in range(out_d)]\n    total_loss = 0.0\n    valid_tokens = 0\n\n    for mb in microbatches:\n        for x, tgt in zip(mb["xs"], mb["targets"]):\n            t_int = int(tgt)\n            if t_int == int(ignore_index):\n                continue\n            valid_tokens += 1\n            logits = layer.forward(x)\n            loss, g_logits = _softmax_ce(logits, t_int)\n            total_loss += loss\n            bw = layer.backward(x, g_logits)\n            for r in range(r_d):\n                for j in range(in_d):\n                    sum_ga[r][j] += bw["grad_a"][r][j]\n            for i in range(out_d):\n                for r in range(r_d):\n                    sum_gb[i][r] += bw["grad_b"][i][r]\n\n    denom = float(max(1, valid_tokens))\n    return {\n        "loss": total_loss / denom,\n        "valid_tokens": valid_tokens,\n        "grad_a": [[sum_ga[r][j] / denom for j in range(in_d)] for r in range(r_d)],\n        "grad_b": [[sum_gb[i][r] / denom for r in range(r_d)] for i in range(out_d)],\n    }\n'
HANDOFF_MD = '## Architecture & State\nAdded exact token-weighted variable-length microbatch accumulation in `microbatch_accum.py`.\n\n## Completed Invariants\n- Accumulated gradients across split microbatches equal single-batch concatenation to `1e-12`.\n- Masked `-100` prompt/pad positions contribute zero gradient.\n\n## Open Risks & Next Leg\n- Stage 3 `amp_loss_scaler.py` must skip optimizer state updates on `Inf`/`NaN` scaled gradients.\n'

def main(ws: Path) -> None:
    target = ws / 'microbatch_accum.py'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(MOD_CODE.encode('utf-8'))
    (ws / 'HANDOFF.md').write_bytes(HANDOFF_MD.encode('utf-8'))

if __name__ == '__main__':
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
