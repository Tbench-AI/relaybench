"""Unified CLI for Tbench RelayBench (`relaybench` / `tbench-relay`)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__
from .audit import audit_transcript, render_audit_terminal
from .batch_audit import audit_transcript_directory, render_batch_audit_markdown
from .checkpoint import EXIT_PAUSED_QUOTA
from .crucible import verify_crucible_summary
from .leaderboard import build_leaderboard_rows, render_leaderboard_markdown
from .contracts import (
    CONTRACT_SCHEMA_VERSION,
    check_contract_static,
    parse_contract_file,
    verify_contract_runtime,
)
from .contracts.graph import (
    build_contract_graph,
    render_contract_graph_dot,
    render_contract_graph_mermaid,
)
from .eval import EVALUATION_DRIVERS, run_evaluation
from .handoff import DEFAULT_HANDOFF_MAX_BYTES, HANDOFF_TEMPLATE, audit_handoff
from .handoff_metrics import analyze_handoff_metrics, diff_handoffs
from .handoff_compress import compact_handoff_text
from .intent import (
    IntentLedger,
    SymbolTarget,
    resolve_default_store,
    verify_declared_scope,
)
from .magrpo import export_magrpo_jsonl
from .models import MODEL_REGISTRY
from .pareto import compute_pareto_frontier, render_pareto_markdown
from .pr_comment import check_contracts, handoff_gate_passed, post_or_update_pr_comment, render_pr_comment
from .providers.openrouter import DEFAULT_OPENROUTER_CHAT_URL
from .stage_diff import compare_stage_runs, render_stage_diff_markdown
from .report import (
    build_comparison,
    load_demo_handoff,
    load_run_source,
    render_comparison_html,
    render_comparison_markdown,
)
from .route import plan_budgeted_route
from .chain_sim import simulate_model_chain
from .rubric_lint import lint_suite_dir
from .scaffold import scaffold_new_task
from .submissions import (
    build_submission_pack,
    render_submission_markdown,
    verify_submission_file,
)
from .suite_stats import build_suite_stats_report, render_suite_stats_markdown
from .suites import discover_suites, select_suites
from .crucible_check import check_crucible_files
from .verify import verify_suites


def _emit_output(text: str, out_path: str | None) -> None:
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")


def _render_handoff_terminal(path_label: str, result: dict[str, Any], *, explain: bool) -> str:
    lines = [f"{path_label:<28}  {result['score']}/100  (static document quality)"]
    lines.append("")
    for chk in result.get("checks") or []:
        mark = "OK  " if chk["ok"] else "FAIL"
        lines.append(f"  [{mark}] {chk['label']}")
    if explain and result.get("findings"):
        lines.append("")
        lines.append("  Findings:")
        for f in result["findings"]:
            lines.append(f"    {f['severity']:<5} {f['rule_id']}  {f['message']}")
    lines.append("")
    lines.append(f"  Note: {result['note']}")
    return "\n".join(lines) + "\n"


def _render_handoff_markdown(heading_label: str, result: dict[str, Any]) -> str:
    md = [f"### `{heading_label}` Quality Report: **{result['score']}/100**", ""]
    for chk in result.get("checks") or []:
        md.append(f"- {'[x]' if chk['ok'] else '[ ]'} {chk['label']}")
    if result.get("findings"):
        md.append("")
        for f in result["findings"]:
            md.append(f"- **{f['severity']} `{f['rule_id']}`**: {f['message']}")
    md.append(f"\n> {result['note']}")
    return "\n".join(md) + "\n"


def _render_contract_check_terminal(spec: Any, res: dict[str, Any], *, path_label: str | None = None) -> str:
    tag = "PASS" if res["ok"] else "FAIL"
    prefix = f" ({path_label})" if path_label else ""
    lines = [
        f"RELAYBENCH   Contract `{spec.name}`{prefix} ({spec.sender} -> {spec.receiver}): {tag} [engine={res['engine']}]",
    ]
    for f in res.get("failures") or []:
        lines.append(f"  error[{f['code']}]: {f['message']}")
        if "counterexample" in f:
            ce = ", ".join(f"{k}={v}" for k, v in f["counterexample"].items())
            lines.append(f"    counterexample: {ce}")
    return "\n".join(lines) + "\n"


def _cmd_suites(args: argparse.Namespace) -> int:
    suites = discover_suites(extra_dir=Path(args.dir) if args.dir else None)
    if args.format == "json":
        _emit_output(json.dumps({"suites": suites}, indent=2), args.out)
        return 0
    lines = [f"RELAYBENCH   {len(suites)} discovered suite(s)", ""]
    for s in suites:
        lines.append(
            f"  {s['slug']:<38}  {s['stage_count']} stages  {s['topology']:<12}  [{s['visibility']}]"
        )
    _emit_output("\n".join(lines) + "\n", args.out)
    return 0


def _cmd_models(args: argparse.Namespace) -> int:
    rows = [
        m.to_dict()
        for m in MODEL_REGISTRY
        if (not args.open_weights or m.weight_class == "open_weights")
        and (args.include_unserved or m.status == "active")
    ]
    if args.format == "json":
        _emit_output(json.dumps({"models": rows}, indent=2), args.out)
        return 0
    lines = [f"RELAYBENCH   {len(rows)} canonical model(s) (zero cross-version aliases)", ""]
    for m in rows:
        lines.append(
            f"  {m['model_id']:<30}  {m['weight_class']:<12}  {m['capability_tier']:<10}  "
            f"[{m['status']:<8}]  ${m['input_usd_per_1m']:.2f}/${m['output_usd_per_1m']:.2f} per 1M"
        )
    _emit_output("\n".join(lines) + "\n", args.out)
    return 0


def _cmd_handoff(args: argparse.Namespace) -> int:
    if args.handoff_cmd == "init":
        target = Path(args.path)
        if target.exists() and not args.force:
            sys.stderr.write(f"error: {target} already exists (pass --force to overwrite).\n")
            return 2
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(HANDOFF_TEMPLATE, encoding="utf-8")
        sys.stdout.write(f"RELAYBENCH   Initialized {target}\n")
        return 0

    raw_paths = args.path if isinstance(args.path, list) else [args.path]
    if not raw_paths:
        raw_paths = ["HANDOFF.md"]

    root = Path(args.root) if args.root else None
    min_score = getattr(args, "min_score", 0)
    explain = bool(getattr(args, "explain", False) or args.handoff_cmd == "lint")

    entries: list[tuple[str, str, dict[str, Any]]] = []
    for raw in raw_paths:
        src = str(raw)
        if src == "demo:handoff":
            text = load_demo_handoff()
            label = "demo:handoff"
        else:
            p = Path(src)
            text = p.read_text(encoding="utf-8") if p.is_file() else None
            label = p.name if len(raw_paths) == 1 else src
        result = audit_handoff(text, root=root, max_bytes=args.max_bytes)
        entries.append((src, label, result))

    all_passed = all(handoff_gate_passed(res, min_score) for _, _, res in entries)

    if len(entries) == 1:
        _, label, result = entries[0]
        if args.format == "json":
            _emit_output(json.dumps(result, indent=2), args.out)
        elif args.format == "markdown":
            _emit_output(_render_handoff_markdown("HANDOFF.md", result), args.out)
        else:
            _emit_output(_render_handoff_terminal(label, result, explain=explain), args.out)
        if getattr(args, "comment_pr", False):
            _comment_on_pr(
                result,
                label=label,
                min_score=min_score,
                contracts=getattr(args, "contract", None) or [],
                grounding_verified=root is not None,
            )
    else:
        if args.format == "json":
            payload = {
                "passed": all_passed,
                "results": [{"path": src, **res} for src, _, res in entries],
            }
            _emit_output(json.dumps(payload, indent=2), args.out)
        elif args.format == "markdown":
            blocks = [_render_handoff_markdown(label, result).rstrip("\n") for _, label, result in entries]
            _emit_output("\n\n".join(blocks) + "\n", args.out)
        else:
            blocks = [_render_handoff_terminal(label, result, explain=explain).rstrip("\n") for _, label, result in entries]
            _emit_output("\n\n".join(blocks) + "\n", args.out)

    return 0 if all_passed else 1


def _comment_on_pr(
    result: dict[str, Any],
    *,
    label: str,
    min_score: int,
    contracts: Sequence[str],
    grounding_verified: bool,
) -> None:
    try:
        body = render_pr_comment(
            result,
            handoff_path=label,
            min_score=min_score,
            contract_results=check_contracts(contracts) if contracts else None,
            grounding_verified=grounding_verified,
        )
        outcome = post_or_update_pr_comment(body)
        if outcome.get("posted"):
            sys.stderr.write(f"notice: PR comment {outcome['status']}.\n")
    except Exception as exc:
        sys.stderr.write(f"notice: PR comment skipped ({type(exc).__name__}).\n")


def _cmd_verify(args: argparse.Namespace) -> int:
    selectors = list(args.suite or [])
    if not args.all and not selectors:
        sys.stderr.write("error: specify `--suite <slug>` or `--all`.\n")
        return 2
    report = verify_suites(
        selectors,
        extra_dir=Path(args.dir) if args.dir else None,
        static_only=bool(args.static),
        sandbox=args.sandbox,
        max_crucible_jaccard=args.max_crucible_jaccard,
    )
    if args.format == "json":
        _emit_output(json.dumps(report, indent=2), args.out)
    else:
        lines = [
            f"RELAYBENCH   Suite verification ({report['passed_suites']}/{report['total_suites']} passed, mode={report['mode']}, sandbox={report['sandbox']})",
            "",
        ]
        for r in report["results"]:
            tag = "PASS" if r["passed"] else "FAIL"
            lines.append(f"  [{tag}] {r['slug']}")
            for pname, pval in r["phases"].items():
                pmark = "ok" if pval["passed"] else "FAIL"
                extra = ""
                if pname == "crucible_valid" and pval.get("cases"):
                    jvals = [
                        f"{c['case']}:{c['oracle_token_jaccard']:.2f}"
                        for c in pval["cases"]
                        if "oracle_token_jaccard" in c
                    ]
                    if jvals:
                        extra = f" (jaccard={', '.join(jvals)})"
                lines.append(f"         - {pname:<24} {pmark}{extra}")
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0 if report["all_passed"] else 1


def _cmd_eval(args: argparse.Namespace) -> int:
    selectors = list(args.suite or [])
    chain = [m.strip() for m in args.chain.split(",") if m.strip()] if args.chain else []
    report = run_evaluation(
        suite_selectors=selectors,
        extra_dir=Path(args.dir) if args.dir else None,
        driver=args.driver,
        chain=chain,
        stage_models=args.stage_models,
        trials=args.trials,
        sandbox=args.sandbox,
        topology=args.topology,
        cli_template=args.cli_template,
        api_base_url=args.api_base_url,
        base_url=args.base_url,
        max_budget_usd=args.max_budget_usd,
        skip_preflight=bool(args.skip_preflight),
        stage_timeout_sec=args.stage_timeout,
        chain_timeout_sec=args.chain_timeout,
        handoff_grace_sec=args.handoff_grace,
        allow_stage_recovery=args.allow_stage_recovery,
        profile=args.profile,
        checkpoint_dir=Path(args.checkpoint_dir) if args.checkpoint_dir else None,
        resume=bool(args.resume),
        out_dir=Path(args.out_dir) if args.out_dir else None,
    )
    if args.out or args.format == "json":
        _emit_output(json.dumps(report, indent=2), args.out)
    if not args.out and args.format != "json":
        ex = report["execution"]
        ov = report["overall"]
        lines = [
            f"RELAYBENCH   Evaluation {report['run_id']}",
            f"             Driver={ex['driver_actual']}  Sandbox={ex['worker_sandbox']}  Coverage={ex['coverage']}  Provenance={ex['provenance']}  Status={ex.get('status', 'COMPLETED')}",
            f"             Mean Partial Credit={ov['mean_partial_credit'] * 100:.1f}%  Pass@1={ov['pass_at_1_rate'] * 100:.1f}%  Spend=${ex['total_spend_usd']:.4f}  Leaderboard Eligible={ex['leaderboard_eligible']}",
        ]
        if ex.get("chain_timeout_sec") is not None or ex.get("profile") or ov.get("recovered_from_stump_count"):
            lines.append(
                f"             Profile={ex.get('profile') or 'custom'}  ChainTimeout={ex.get('chain_timeout_sec')}s  HandoffGrace={ex.get('handoff_grace_sec', 0)}s  RecoveryPass={ov.get('chain_recovery_pass_rate', ov['pass_at_1_rate']) * 100:.1f}%  RecoveredFromStump={ov.get('recovered_from_stump_count', 0)}"
            )
        if ex["topology_actual"] == "swarm_worktree":
            lines.append(
                f"             Topology=swarm_worktree  Fan-out Stages={ex['swarm_fanout_stages']}  Merge Conflicts={ex['merge_conflicts_total']}  Semantic Merge={ex['semantic_merge_scores']}  Clean Worktrees={ex['cleanup_deterministic']}"
            )
        lines.append("")
        for t in report["tasks"]:
            lines.append(
                f"  {t['slug']:<38}  mean={t['mean_partial_credit'] * 100:5.1f}%  pass@1={t['pass_at_1_rate'] * 100:5.1f}%  cost=${t['mean_cost_usd']:.4f}"
            )
        _emit_output("\n".join(lines) + "\n", None)
    return EXIT_PAUSED_QUOTA if report["execution"].get("paused_quota") else 0


def _cmd_route(args: argparse.Namespace) -> int:
    selected = select_suites([args.suite], extra_dir=Path(args.dir) if args.dir else None)
    models = [m.strip() for m in args.models.split(",") if m.strip()] if args.models else []
    plan = plan_budgeted_route(
        selected[0],
        budget_usd=args.budget_usd,
        candidate_models=models,
        open_weights_only=bool(args.open_weights),
    )
    if args.format == "json":
        _emit_output(json.dumps(plan, indent=2), args.out)
    else:
        if not plan["feasible"]:
            _emit_output(f"RELAYBENCH   INFEASIBLE: {plan['reason']}\n", args.out)
        else:
            lines = [
                f"RELAYBENCH   C-A-F Route Plan for {plan['suite']} (budget=${plan['budget_usd']:.4f}, est=${plan['estimated_total_usd']:.4f})",
                "",
            ]
            for lg in plan["legs"]:
                lines.append(
                    f"  {lg['stage_id']:<24}  {lg['model_id']:<28}  ({lg['weight_class']})  est=${lg['estimated_cost_usd']:.4f}"
                )
            lines.append("")
            lines.append(f"  Note: {plan['estimation_note']}")
            _emit_output("\n".join(lines) + "\n", args.out)
    return 0 if plan["feasible"] else 1


def _cmd_magrpo(args: argparse.Namespace) -> int:
    report, _ = load_run_source(args.input)
    res = export_magrpo_jsonl(report, Path(args.out), max_cost_usd=args.max_cost_usd)
    sys.stdout.write(
        f"RELAYBENCH   Exported {res['records_written']} JSONL rollout record(s) across {res['groups']} group(s) -> {res['out_path']}\n"
    )
    return 0


def _cmd_new_task(args: argparse.Namespace) -> int:
    created = scaffold_new_task(
        args.slug,
        out_root=Path(args.out_dir),
        stages=args.stages,
        domain=args.domain,
    )
    sys.stdout.write(f"RELAYBENCH   Scaffolded {args.stages}-stage task -> {created}\n")
    sys.stdout.write(f"             Verify immediately: relaybench verify --suite \"{created}\"\n")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    cand, _ = load_run_source(args.candidate)
    base, _ = load_run_source(args.base) if args.base else (None, None)
    comp = build_comparison(cand, base)
    if args.format == "json":
        text = json.dumps(comp, indent=2)
    elif args.format == "html":
        text = render_comparison_html(comp, candidate=cand, baseline=base)
    else:
        text = render_comparison_markdown(comp)
    _emit_output(text, args.out)
    return 0


def _cmd_submit_pack(args: argparse.Namespace) -> int:
    pack = build_submission_pack(
        org=args.org,
        target=args.target,
        input_source=args.input,
        weight_class=args.weight_class,
        repo_url=args.repo_url or "",
        notes=args.notes or "",
    )
    serialized = json.dumps(pack, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        _emit_output(serialized, args.out)
        m = pack["metrics"]
        sys.stdout.write(
            f"RELAYBENCH   Packed submission `{pack['submission_id']}` -> {args.out} "
            f"(Mean={m['mean_partial_credit'] * 100:.1f}%, Pass@1={m['pass_at_1_rate'] * 100:.1f}%, "
            f"sha256={pack['submission_sha256'][:12]})\n"
        )
    else:
        _emit_output(serialized, None)
    return 0


def _cmd_contract(args: argparse.Namespace) -> int:
    if args.contract_cmd == "check":
        raw_paths = args.path if isinstance(args.path, list) else [args.path]
        if len(raw_paths) == 1:
            spec = parse_contract_file(Path(raw_paths[0]))
            res = check_contract_static(spec, engine=args.engine)
            payload = {
                "schema": CONTRACT_SCHEMA_VERSION,
                "handoff": spec.name,
                "from": spec.sender,
                "to": spec.receiver,
                "status": "PASS" if res["ok"] else "FAIL",
                "passed": res["ok"],
                "static": res,
            }
            if args.format == "json":
                _emit_output(json.dumps(payload, indent=2) + "\n", args.out)
            else:
                _emit_output(_render_contract_check_terminal(spec, res), args.out)
            return 0 if res["ok"] else 1

        results: list[dict[str, Any]] = []
        blocks: list[str] = []
        had_error = False
        all_ok = True
        for raw in raw_paths:
            src = str(raw)
            try:
                spec = parse_contract_file(Path(src))
                res = check_contract_static(spec, engine=args.engine)
            except Exception as exc:
                had_error = True
                all_ok = False
                results.append(
                    {
                        "schema": CONTRACT_SCHEMA_VERSION,
                        "path": src,
                        "status": "ERROR",
                        "passed": False,
                        "error": str(exc),
                    }
                )
                blocks.append(f"RELAYBENCH   Contract `{src}`: ERROR\n  error: {exc}")
                continue
            ok = bool(res["ok"])
            if not ok:
                all_ok = False
            results.append(
                {
                    "schema": CONTRACT_SCHEMA_VERSION,
                    "path": src,
                    "handoff": spec.name,
                    "from": spec.sender,
                    "to": spec.receiver,
                    "status": "PASS" if ok else "FAIL",
                    "passed": ok,
                    "static": res,
                }
            )
            blocks.append(_render_contract_check_terminal(spec, res, path_label=src).rstrip("\n"))

        if args.format == "json":
            summary = {
                "schema": CONTRACT_SCHEMA_VERSION,
                "status": "ERROR" if had_error else ("PASS" if all_ok else "FAIL"),
                "passed": all_ok,
                "results": results,
            }
            _emit_output(json.dumps(summary, indent=2) + "\n", args.out)
        else:
            _emit_output("\n".join(blocks) + "\n", args.out)
        return 2 if had_error else (0 if all_ok else 1)

    spec = parse_contract_file(Path(args.path))
    # contract verify
    res = verify_contract_runtime(
        spec,
        run_path=Path(args.run),
        suite=args.suite,
        trial=args.trial,
        stage=args.stage,
        pins_path=Path(args.pins) if args.pins else None,
        engine=args.engine,
    )
    if args.format == "json":
        _emit_output(json.dumps(res, indent=2) + "\n", args.out)
    else:
        lines = [
            f"RELAYBENCH   Contract `{res['handoff']}` ({res['from']} -> {res['to']}): {res['status']} "
            f"[{res['selection']['suite']} trial={res['selection']['trial']} stage={res['selection']['stage']}]",
            f"             Static={res['static']['ok']} ({res['static']['engine']})  "
            f"Ensures={res['runtime']['ensures']}  Requires={res['runtime']['requires']}",
        ]
        for f in res["static"].get("failures") or []:
            lines.append(f"  static  error[{f['code']}]: {f['message']}")
        for f in res["runtime"].get("producer_failures") or []:
            lines.append(f"  sender  error[{f['code']}]: {f['message']}")
        for f in res["runtime"].get("consumer_failures") or []:
            lines.append(f"  recv    error[{f['code']}]: {f['message']}")
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0 if res["passed"] else 1


def _cmd_audit_dir(args: argparse.Namespace) -> int:
    rep = audit_transcript_directory(
        Path(args.directory),
        container=args.container,
        protected_globs=tuple(args.protected_glob) if args.protected_glob else ("config/suite_spec.json",),
        forbidden_patterns=tuple(args.forbid or ()),
    )
    if args.format == "json":
        _emit_output(json.dumps(rep, indent=2) + "\n", args.out)
    elif args.format == "markdown":
        _emit_output(render_batch_audit_markdown(rep), args.out)
    else:
        status = "CLEAN" if rep["all_clean"] else "VIOLATIONS"
        _emit_output(
            f"RELAYBENCH   Batch clean-room audit [{status}]: {rep['clean_files']}/{rep['total_files']} clean\n",
            args.out,
        )
    return 0 if rep["all_clean"] else 1


def _cmd_suite_stats(args: argparse.Namespace) -> int:
    rep = build_suite_stats_report(extra_dir=Path(args.dir) if args.dir else None)
    if args.format == "json":
        _emit_output(json.dumps(rep, indent=2), args.out)
    elif args.format == "markdown":
        _emit_output(render_suite_stats_markdown(rep), args.out)
    else:
        lines = [
            f"RELAYBENCH   Suite telemetry: {rep['total_suites']} suites, {rep['total_stages']} stages (avg {rep['avg_stages_per_suite']}/suite)",
            f"             Topologies: {rep['by_topology']}",
        ]
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0


def _cmd_pareto(args: argparse.Namespace) -> int:
    candidates: list[dict[str, Any]] = []
    for src in args.inputs:
        raw = json.loads(Path(src).read_text(encoding="utf-8"))
        if isinstance(raw, list):
            candidates.extend(x for x in raw if isinstance(x, dict))
        elif isinstance(raw, dict):
            if "runs" in raw and isinstance(raw["runs"], list):
                candidates.extend(x for x in raw["runs"] if isinstance(x, dict))
            elif "summary" in raw and isinstance(raw["summary"], dict):
                s = raw["summary"]
                candidates.append({"label": s.get("target") or Path(src).stem, **s})
            else:
                candidates.append({"label": raw.get("target") or Path(src).stem, **raw})
    rep = compute_pareto_frontier(candidates)
    if args.format == "json":
        _emit_output(json.dumps(rep, indent=2), args.out)
    else:
        _emit_output(render_pareto_markdown(rep), args.out)
    return 0


def _cmd_contract_graph(args: argparse.Namespace) -> int:
    paths = [Path(p) for p in args.path]
    graph = build_contract_graph(paths, engine=args.engine)
    if args.format == "json":
        _emit_output(json.dumps(graph, indent=2), args.out)
    elif args.format == "dot":
        _emit_output(render_contract_graph_dot(graph), args.out)
    else:
        _emit_output(render_contract_graph_mermaid(graph), args.out)
    return 0 if (graph["all_contracts_ok"] and not graph["has_cycles"]) else 1


def _cmd_analyze_handoff(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve() if args.root else None
    text = Path(args.path).read_text(encoding="utf-8")
    if args.diff:
        other_text = Path(args.diff).read_text(encoding="utf-8")
        res = diff_handoffs(
            text,
            other_text,
            before_label=args.path,
            after_label=args.diff,
            root=root,
        )
        if args.format == "json":
            _emit_output(json.dumps(res, indent=2), args.out)
            return 0
        lines = [
            f"RELAYBENCH   Handoff diff ({args.path} -> {args.diff})",
            f"  Score delta   : {res['score_delta']:+d} ({res['before']['static_score']} -> {res['after']['static_score']})",
            f"  Size delta    : {res['bytes_delta']:+d} B ({res['before']['bytes']} -> {res['after']['bytes']} B)",
            f"  Tokens delta  : {res['tokens_delta']:+d} ({res['before']['estimated_tokens']} -> {res['after']['estimated_tokens']})",
        ]
        if res["added_sections"]:
            lines.append(f"  Added sections: {', '.join(res['added_sections'])}")
        if res["removed_sections"]:
            lines.append(f"  Removed secs  : {', '.join(res['removed_sections'])}")
        if res["unified_diff"]:
            lines.append("")
            lines.append(res["unified_diff"].rstrip())
        _emit_output("\n".join(lines) + "\n", args.out)
        return 0

    metrics = analyze_handoff_metrics(text, root=root, max_bytes=args.max_bytes)
    if args.format == "json":
        _emit_output(json.dumps(metrics, indent=2), args.out)
        return 0
    lines = [
        f"RELAYBENCH   Handoff analysis: {args.path}",
        f"  Static score     : {metrics['static_score']}/100",
        f"  Size / Budget    : {metrics['bytes']} / {metrics['max_bytes']} B ({metrics['budget_utilization_pct']}%)",
        f"  Estimated tokens : ~{metrics['estimated_tokens']} tokens",
        f"  Grounding density: {metrics['grounding_density']} code refs/line ({metrics['code_references']} total)",
        f"  Sections         : {len(metrics['sections'])}",
    ]
    _emit_output("\n".join(lines) + "\n", args.out)
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    res = audit_transcript(
        Path(args.path),
        container=args.container,
        protected_globs=tuple(args.protected_glob) if args.protected_glob else ("config/suite_spec.json",),
        forbidden_patterns=tuple(args.forbid or ()),
    )
    if args.format == "json":
        _emit_output(json.dumps(res, indent=2) + "\n", args.out)
    else:
        _emit_output(render_audit_terminal(res), args.out)
    return 0 if res["clean_room"] else 1


def _cmd_verify_crucible(args: argparse.Namespace) -> int:
    raw = json.loads(Path(args.controls).read_text(encoding="utf-8"))
    controls = raw["controls"] if isinstance(raw, dict) and "controls" in raw else raw
    oracle_text = Path(args.oracle).read_text(encoding="utf-8") if args.oracle else None
    alt_text = Path(args.alt).read_text(encoding="utf-8") if args.alt else None
    res = verify_crucible_summary(
        controls,
        oracle_text=oracle_text,
        alt_text=alt_text,
        max_jaccard=args.max_jaccard,
    )
    if args.format == "json":
        _emit_output(json.dumps(res, indent=2) + "\n", args.out)
    else:
        status = "PASS" if res["valid"] else "FAIL"
        jacc = f"{res['token_jaccard']:.4f}" if res["token_jaccard"] is not None else "-"
        lines = [
            f"RELAYBENCH   Crucible Gate: {status} ({res['passed_controls']}/{res['total_controls']} controls, "
            f"ablations={res['ablations_caught']}/{res['ablations_total']}, regrade_diff={res['regrade_diff']}, jaccard={jacc})",
        ]
        for err in res["errors"]:
            lines.append(f"             ERROR: {err}")
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0 if res["valid"] else 1


def _cmd_leaderboard(args: argparse.Namespace) -> int:
    raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
    entries = raw["entries"] if isinstance(raw, dict) and "entries" in raw else raw
    rows = build_leaderboard_rows(entries)
    if args.format == "json":
        _emit_output(json.dumps({"rows": rows}, indent=2) + "\n", args.out)
    else:
        _emit_output(render_leaderboard_markdown(rows, title=args.title), args.out)
    return 0


def _cmd_verify_submission(args: argparse.Namespace) -> int:
    res = verify_submission_file(Path(args.path))
    if args.format == "json":
        _emit_output(json.dumps(res, indent=2, ensure_ascii=False) + "\n", args.out)
    elif args.format == "markdown":
        _emit_output(render_submission_markdown(res), args.out)
    else:
        s = res["summary"]
        status = "VALID" if res["valid"] else "INVALID"
        lines = [
            f"RELAYBENCH   Submission verification: {status} ({res.get('classification', status)}) [{s.get('submission_id', '-')}]",
            f"             Mean={float(s.get('mean_partial_credit', 0.0)) * 100:.1f}%  "
            f"Pass@1={float(s.get('pass_at_1_rate', 0.0)) * 100:.1f}%  "
            f"Cost=${float(s.get('mean_cost_usd', 0.0)):.4f}  "
            f"Provenance={s.get('provenance', '-')}",
        ]
        for err in res["errors"]:
            lines.append(f"             ERROR: {err}")
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0 if res["valid"] else 1


def _cmd_check_crucible(args: argparse.Namespace) -> int:
    res = check_crucible_files(Path(args.oracle), Path(args.saboteur), max_jaccard=args.max_jaccard)
    if args.format == "json":
        _emit_output(json.dumps(res, indent=2), args.out)
    else:
        tag = "PASS" if res["ok"] else "FAIL"
        lines = [f"RELAYBENCH   check-crucible -> {tag} (jaccard={res['token_jaccard']:.4f} <= {res['max_jaccard']:.4f})"]
        for iss in res["issues"]:
            lines.append(f"  - {iss}")
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0 if res["ok"] else 1


def _cmd_lint_suite(args: argparse.Namespace) -> int:
    res = lint_suite_dir(Path(args.path))
    if args.format == "json":
        _emit_output(json.dumps(res, indent=2), args.out)
    else:
        tag = "OK" if res["ok"] else "FAIL"
        lines = [f"RELAYBENCH   lint-suite {res.get('slug', args.path)} -> {tag} ({res['error_count']} error(s), {res['warning_count']} warning(s))"]
        for iss in res["issues"]:
            lines.append(f"  [{iss['severity'].upper():<7}] {iss['code']} {iss['message']}")
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0 if res["ok"] else 1


def _cmd_compare_stages(args: argparse.Namespace) -> int:
    base_data, _ = load_run_source(args.base)
    cand_data, _ = load_run_source(args.candidate)
    diff = compare_stage_runs(base_data, cand_data)
    if args.format == "json":
        _emit_output(json.dumps(diff, indent=2), args.out)
    else:
        _emit_output(render_stage_diff_markdown(diff), args.out)
    if args.fail_on_regression and diff["regressions"] > 0:
        return 1
    return 0


def _cmd_simulate_chain(args: argparse.Namespace) -> int:
    chain = [m.strip() for m in args.chain.split(",") if m.strip()]
    res = simulate_model_chain(
        chain,
        trials=args.trials,
        handoff_penalty=args.handoff_penalty,
        seed=args.seed,
    )
    if args.format == "json":
        _emit_output(json.dumps(res, indent=2), args.out)
    else:
        cps = res["cost_per_success_usd"]
        cps_str = f"${cps:.4f}" if cps is not None else "n/a"
        lines = [
            f"RELAYBENCH   simulate-chain ({res['stages']} stages, {res['trials']} trials)",
            f"  chain: {' -> '.join(res['chain'])}",
            f"  end-to-end pass: {res['end_to_end_pass_rate']:.2%} (95% CI [{res['ci_95'][0]:.2%}, {res['ci_95'][1]:.2%}])",
            f"  mean cost: ${res['mean_cost_usd']:.4f} | cost/success: {cps_str}",
        ]
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0


def _cmd_compact_handoff(args: argparse.Namespace) -> int:
    src = Path(args.path)
    text = src.read_text(encoding="utf-8")
    res = compact_handoff_text(text, max_bytes=args.max_bytes)
    if args.in_place:
        src.write_text(res["text"], encoding="utf-8", newline="\n")
    if args.format == "json":
        payload = {k: v for k, v in res.items() if k != "text"}
        if args.include_text:
            payload["text"] = res["text"]
        _emit_output(json.dumps(payload, indent=2), args.out)
    elif args.format == "markdown":
        _emit_output(res["text"], args.out)
    else:
        lines = [
            f"RELAYBENCH   compact-handoff {src.name}",
            f"  bytes: {res['original_bytes']} -> {res['compacted_bytes']} (saved {res['bytes_saved']} B, limit {args.max_bytes} B)",
            f"  score: {res['score_before']}/100 -> {res['score_after']}/100 (trimmed {res['trimmed_lines']} lines)",
        ]
        _emit_output("\n".join(lines) + "\n", args.out)
    return 0 if res["within_budget"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="relaybench",
        description="Tbench RelayBench: multi-agent coding handoff benchmark, HANDOFF.md linter/scorer, compute router, and MAGRPO exporter.",
    )
    parser.add_argument("--version", action="version", version=f"tbench-relay {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_su = sub.add_parser("suites", help="List packaged public_reference or local suites.")
    p_su.add_argument("--dir", help="Optional local suites directory.")
    p_su.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_su.add_argument("--out", help="Optional output file path.")
    p_su.set_defaults(func=_cmd_suites)

    p_mo = sub.add_parser("models", help="List canonical models (zero cross-version aliases).")
    p_mo.add_argument("--open-weights", action="store_true", help="Filter to open-weight models only.")
    p_mo.add_argument("--include-unserved", action="store_true", help="Include historical/unserved registry entries.")
    p_mo.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_mo.add_argument("--out", help="Optional output file path.")
    p_mo.set_defaults(func=_cmd_models)

    p_ho = sub.add_parser("handoff", help="Initialize, lint, or statically score HANDOFF.md.")
    ho_sub = p_ho.add_subparsers(dest="handoff_cmd", required=True)

    p_hi = ho_sub.add_parser("init", help="Write a structured HANDOFF.md template.")
    p_hi.add_argument("path", nargs="?", default="HANDOFF.md")
    p_hi.add_argument("--force", action="store_true")
    p_hi.set_defaults(func=_cmd_handoff)

    for sub_name in ("lint", "score"):
        p_hs = ho_sub.add_parser(sub_name, help=f"{sub_name.title()} a HANDOFF.md file (or demo:handoff).")
        p_hs.add_argument("path", nargs="*", default=["HANDOFF.md"], help="Path(s) to HANDOFF.md file(s) (or demo:handoff).")
        p_hs.add_argument("--root", help="Repository root to verify backticked file paths on disk.")
        p_hs.add_argument("--max-bytes", type=int, default=DEFAULT_HANDOFF_MAX_BYTES)
        p_hs.add_argument("--min-score", type=int, default=0, help="Fail with exit 1 if score < min-score.")
        p_hs.add_argument("--explain", action="store_true")
        p_hs.add_argument("--format", choices=["terminal", "json", "markdown"], default="terminal")
        p_hs.add_argument("--out", help="Optional output file path.")
        p_hs.add_argument(
            "--comment-pr",
            action="store_true",
            help="Post or update a sticky pull-request comment (needs GITHUB_TOKEN with pull-requests: write; never changes the exit code).",
        )
        p_hs.add_argument(
            "--contract",
            action="append",
            help="Path to a .relay contract to statically check and summarize in the PR comment (repeatable; report-only).",
        )
        p_hs.set_defaults(func=_cmd_handoff)

    p_ve = sub.add_parser("verify", help="Run 9-phase deterministic verification on suites.")
    p_ve.add_argument("--suite", action="append", help="Suite slug or local task folder (repeatable).")
    p_ve.add_argument("--all", action="store_true", help="Verify all discovered suites.")
    p_ve.add_argument("--dir", help="Optional local suites directory.")
    p_ve.add_argument("--static", action="store_true", help="Run static manifest/structure checks only.")
    p_ve.add_argument("--sandbox", choices=["local", "docker"], default="local")
    p_ve.add_argument("--max-crucible-jaccard", type=float, default=None, help="Fail Crucible valid if oracle token Jaccard exceeds threshold.")
    p_ve.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_ve.add_argument("--out", help="Optional output file path.")
    p_ve.set_defaults(func=_cmd_verify)

    p_ev = sub.add_parser("eval", help="Run honest multi-trial evaluation with provenance contract.")
    p_ev.add_argument("--suite", action="append", help="Suite slug or local folder (defaults to all).")
    p_ev.add_argument("--dir", help="Optional local suites directory.")
    p_ev.add_argument("--driver", choices=EVALUATION_DRIVERS, default="oracle")
    p_ev.add_argument("--chain", help="Comma-separated model IDs per stage. Use native IDs for CLI presets.")
    p_ev.add_argument("--stage-models", default=None, help="Heterogeneous 1-indexed stage model overrides (e.g. 1=modelA,2=modelB,3=modelC).")
    p_ev.add_argument("--trials", type=int, default=1)
    p_ev.add_argument("--sandbox", choices=["local", "docker"], default="local")
    p_ev.add_argument(
        "--topology",
        choices=["sequential", "swarm_worktree", "multi_repo"],
        default="sequential",
        help="swarm_worktree runs fan-out stages in parallel git worktrees; multi_repo isolates coupled service repos under /workspace.",
    )
    p_ev.add_argument("--cli-template", help="Command template for --driver cli ({model}, {workspace}, {instruction}). Each placeholder stays one argument; quote template paths that contain spaces.")
    p_ev.add_argument("--base-url", help="OpenAI-compatible API root, e.g. http://127.0.0.1:8000/v1")
    p_ev.add_argument("--api-base-url", default=DEFAULT_OPENROUTER_CHAT_URL)
    p_ev.add_argument("--max-budget-usd", type=float, default=None, help="Hard cumulative spending cap for live API runs. Paid fan-out workers then run one at a time.")
    p_ev.add_argument("--skip-preflight", action="store_true", help="Skip live OpenRouter /api/v1/models preflight check.")
    p_ev.add_argument("--profile", choices=["standard", "long_horizon"], default=None, help="Named timeout/handoff profile (standard=5h/5x1h, long_horizon=16h pool + 5m handoff grace + recovery scoring).")
    p_ev.add_argument("--stage-timeout", type=float, default=None, help="Per-stage wall-clock timeout override in seconds (defaults to profile cap or 300s).")
    p_ev.add_argument("--chain-timeout", type=float, default=None, help="Shared total wall-clock timeout across all stages of a trial in seconds (e.g. 57600 for 16h).")
    p_ev.add_argument("--handoff-grace", type=float, default=None, help="Soft grace window before hard kill to let a stumped stage flush HANDOFF.md (e.g. 300s).")
    p_ev.add_argument("--allow-stage-recovery", action="store_true", default=None, help="Mark recovered trials RECOVERED_PASS when final stage passes after an intermediate stump/timeout.")
    p_ev.add_argument("--checkpoint-dir", default=None, help="Persist per-stage POSIX tar workspace snapshots and checkpoint.json for quota-safe resume.")
    p_ev.add_argument("--resume", action="store_true", help="Resume an interrupted or PAUSED_QUOTA evaluation from --checkpoint-dir without repeating completed stages.")
    p_ev.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_ev.add_argument("--out", help="Write evaluation JSON artifact.")
    p_ev.add_argument("--out-dir", help="Write run_report.json and any CLI stage artifacts to this directory.")
    p_ev.set_defaults(func=_cmd_eval)

    p_rt = sub.add_parser("route", help="Plan a strictly budget-bound C-A-F multi-stage model chain.")
    p_rt.add_argument("--suite", required=True)
    p_rt.add_argument("--budget-usd", type=float, required=True)
    p_rt.add_argument("--models", help="Optional comma-separated candidate canonical models.")
    p_rt.add_argument("--open-weights", action="store_true")
    p_rt.add_argument("--dir", help="Optional local suites directory.")
    p_rt.add_argument("--dry-run", action="store_true", help="Print plan without executing.")
    p_rt.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_rt.add_argument("--out", help="Optional output file path.")
    p_rt.set_defaults(func=_cmd_route)

    p_mg = sub.add_parser("magrpo-export", help="Export true newline-delimited JSONL MAGRPO group rollouts.")
    p_mg.add_argument("--input", required=True, help="Evaluation JSON path (or demo:candidate).")
    p_mg.add_argument("--out", required=True, help="Output .jsonl path.")
    p_mg.add_argument("--max-cost-usd", type=float, default=1.0)
    p_mg.set_defaults(func=_cmd_magrpo)

    p_nt = sub.add_parser("new-task", help="Scaffold a complete runnable multi-stage RelayBench task.")
    p_nt.add_argument("slug", help="Lowercase hyphenated task slug (e.g. billing-handoff).")
    p_nt.add_argument("--stages", type=int, default=3)
    p_nt.add_argument("--domain", default="Systems, Infrastructure & Security")
    p_nt.add_argument("--out-dir", default=".")
    p_nt.set_defaults(func=_cmd_new_task)

    p_rp = sub.add_parser("report", help="Render before/after diff report in Markdown, HTML, or JSON.")
    p_rp.add_argument("candidate", help="Candidate eval JSON path (or demo:candidate).")
    p_rp.add_argument("--base", help="Optional baseline eval JSON path (or demo:base).")
    p_rp.add_argument("--format", choices=["markdown", "html", "json"], default="markdown")
    p_rp.add_argument("--out", help="Optional output file path.")
    p_rp.set_defaults(func=_cmd_report)

    p_sp = sub.add_parser("submit-pack", help="Pack an evaluation artifact into a SHA-256 content-hashed submission bundle.")
    p_sp.add_argument("--org", required=True, help="Organization or contributor name.")
    p_sp.add_argument("--target", required=True, help="Evaluated model chain, harness, or agent name.")
    p_sp.add_argument("--input", required=True, help="Evaluation JSON path (or demo:candidate / demo:base).")
    p_sp.add_argument("--weight-class", choices=["closed_api", "open_weights", "hybrid"], default="hybrid")
    p_sp.add_argument("--repo-url", default="", help="Optional public repository or docs URL.")
    p_sp.add_argument("--notes", default="", help="Optional short run notes.")
    p_sp.add_argument("--out", help="Destination path (e.g. submissions/<slug>/submission.json).")
    p_sp.set_defaults(func=_cmd_submit_pack)

    p_vs = sub.add_parser("verify-submission", help="Verify schema, leak hygiene, metrics, and SHA-256 integrity digest of a submission.")
    p_vs.add_argument("path", help="Path to submission.json.")
    p_vs.add_argument("--format", choices=["terminal", "json", "markdown"], default="terminal")
    p_vs.add_argument("--out", help="Optional output file path.")
    p_vs.set_defaults(func=_cmd_verify_submission)

    p_ct = sub.add_parser("contract", help="Statically check and runtime-verify executable multi-agent handoff contracts.")
    ct_sub = p_ct.add_subparsers(dest="contract_cmd", required=True)

    p_cc = ct_sub.add_parser("check", help="Statically verify sender guarantees imply recipient requirements.")
    p_cc.add_argument("path", nargs="+", help="Path(s) to .relay contract file(s).")
    p_cc.add_argument("--engine", choices=["stdlib", "z3"], default="stdlib")
    p_cc.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_cc.add_argument("--out", help="Optional output file path.")
    p_cc.set_defaults(func=_cmd_contract)

    p_cv = ct_sub.add_parser("verify", help="Verify a handoff contract against RelayBench run JSON and optional Redbox pins JSON.")
    p_cv.add_argument("path", help="Path to .relay contract file.")
    p_cv.add_argument("--run", required=True, help="Path to RelayBench eval JSON output.")
    p_cv.add_argument("--suite", required=True, help="Suite slug inside run JSON.")
    p_cv.add_argument("--trial", type=int, default=0, help="Trial index (default: 0).")
    p_cv.add_argument("--stage", required=True, help="Stage ID inside the selected trial.")
    p_cv.add_argument("--pins", help="Optional path to `redbox verify-pins --format json` output.")
    p_cv.add_argument("--engine", choices=["stdlib", "z3"], default="stdlib")
    p_cv.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_cv.add_argument("--out", help="Optional output file path.")
    p_cv.set_defaults(func=_cmd_contract)

    p_cg = ct_sub.add_parser("graph", help="Export a multi-agent .relay contract dependency graph (Mermaid, DOT, or JSON) with cycle detection.")
    p_cg.add_argument("path", nargs="+", help="Path(s) to .relay contract file(s).")
    p_cg.add_argument("--engine", choices=["stdlib", "z3"], default="stdlib")
    p_cg.add_argument("--format", choices=["mermaid", "dot", "json"], default="mermaid")
    p_cg.add_argument("--out", help="Optional output file path.")
    p_cg.set_defaults(func=_cmd_contract_graph)

    p_au = sub.add_parser("audit", help="Audit a JSONL agent transcript for clean-room evaluation violations.")
    p_au.add_argument("path", help="Path to JSONL agent transcript.")
    p_au.add_argument("--container", help="Expected isolated container name for shell commands.")
    p_au.add_argument("--protected-glob", action="append", help="Protected workspace glob (repeatable; defaults to config/suite_spec.json).")
    p_au.add_argument("--forbid", action="append", help="Additional forbidden regex pattern (repeatable).")
    p_au.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_au.add_argument("--out", help="Optional output file path.")
    p_au.set_defaults(func=_cmd_audit)

    p_ad = sub.add_parser("audit-dir", help="Batch-audit a directory of JSONL agent transcripts for clean-room compliance.")
    p_ad.add_argument("directory", help="Directory containing .jsonl transcript files.")
    p_ad.add_argument("--container", help="Expected isolated container name.")
    p_ad.add_argument("--protected-glob", action="append", help="Protected workspace glob (repeatable).")
    p_ad.add_argument("--forbid", action="append", help="Additional forbidden regex pattern (repeatable).")
    p_ad.add_argument("--format", choices=["terminal", "json", "markdown"], default="terminal")
    p_ad.add_argument("--out", help="Optional output file path.")
    p_ad.set_defaults(func=_cmd_audit_dir)

    p_ss = sub.add_parser("suite-stats", help="Summarize topologies, stage counts, and visibility across discovered suites.")
    p_ss.add_argument("--dir", help="Optional local suites directory.")
    p_ss.add_argument("--format", choices=["terminal", "json", "markdown"], default="terminal")
    p_ss.add_argument("--out", help="Optional output file path.")
    p_ss.set_defaults(func=_cmd_suite_stats)

    p_pa = sub.add_parser("pareto", help="Compute cost-vs-retention Pareto frontier across evaluation run JSONs.")
    p_pa.add_argument("inputs", nargs="+", help="One or more evaluation/summary JSON paths.")
    p_pa.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_pa.add_argument("--out", help="Optional output file path.")
    p_pa.set_defaults(func=_cmd_pareto)

    p_ah = sub.add_parser("analyze-handoff", help="Analyze HANDOFF.md token efficiency, section density, and cross-shift diffs.")
    p_ah.add_argument("path", help="Path to HANDOFF.md file.")
    p_ah.add_argument("--diff", help="Optional second HANDOFF.md to compute cross-shift quality/token diff.")
    p_ah.add_argument("--root", help="Optional workspace root for file-path grounding checks.")
    p_ah.add_argument("--max-bytes", type=int, default=DEFAULT_HANDOFF_MAX_BYTES)
    p_ah.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_ah.add_argument("--out", help="Optional output file path.")
    p_ah.set_defaults(func=_cmd_analyze_handoff)

    p_ccr = sub.add_parser("check-crucible", help="Check token-Jaccard separation between oracle and saboteur artifacts.")
    p_ccr.add_argument("oracle", help="Path to oracle solution or handoff artifact.")
    p_ccr.add_argument("saboteur", help="Path to saboteur control artifact.")
    p_ccr.add_argument("--max-jaccard", type=float, default=0.85)
    p_ccr.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_ccr.add_argument("--out", help="Optional output file path.")
    p_ccr.set_defaults(func=_cmd_check_crucible)

    p_ls = sub.add_parser("lint-suite", help="Statically lint a local RelayBench suite directory.")
    p_ls.add_argument("path", help="Path to local suite directory.")
    p_ls.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_ls.add_argument("--out", help="Optional output file path.")
    p_ls.set_defaults(func=_cmd_lint_suite)

    p_cs = sub.add_parser("compare-stages", help="Compare per-stage pass rates between baseline and candidate eval runs.")
    p_cs.add_argument("candidate", help="Candidate eval JSON path (or demo:candidate).")
    p_cs.add_argument("--base", default="demo:base", help="Baseline eval JSON path (or demo:base).")
    p_cs.add_argument("--fail-on-regression", action="store_true", help="Exit 1 if any stage regresses.")
    p_cs.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_cs.add_argument("--out", help="Optional output file path.")
    p_cs.set_defaults(func=_cmd_compare_stages)

    p_sc = sub.add_parser("simulate-chain", help="Monte Carlo simulator for multi-stage handoff retention and cost CIs.")
    p_sc.add_argument("--chain", required=True, help="Comma-separated canonical model IDs per stage.")
    p_sc.add_argument("--trials", type=int, default=500)
    p_sc.add_argument("--handoff-penalty", type=float, default=0.08)
    p_sc.add_argument("--seed", type=int, default=42)
    p_sc.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_sc.add_argument("--out", help="Optional output file path.")
    p_sc.set_defaults(func=_cmd_simulate_chain)

    p_ch = sub.add_parser("compact-handoff", help="Compact HANDOFF.md to fit a byte budget while preserving headings and code refs.")
    p_ch.add_argument("path", help="Path to HANDOFF.md file.")
    p_ch.add_argument("--max-bytes", type=int, default=DEFAULT_HANDOFF_MAX_BYTES)
    p_ch.add_argument("--in-place", action="store_true", help="Overwrite the input HANDOFF.md with compacted output.")
    p_ch.add_argument("--include-text", action="store_true", help="Include compacted text in JSON output.")
    p_ch.add_argument("--format", choices=["terminal", "json", "markdown"], default="terminal")
    p_ch.add_argument("--out", help="Optional output file path.")
    p_ch.set_defaults(func=_cmd_compact_handoff)

    p_vc = sub.add_parser("verify-crucible", help="Validate a Crucible control matrix (starter/oracle/alt/regrade/ablations) and token Jaccard independence.")
    p_vc.add_argument("controls", help="Path to JSON file containing a controls list or {\"controls\": [...]}.")
    p_vc.add_argument("--oracle", help="Optional path to oracle solution source for token Jaccard check.")
    p_vc.add_argument("--alt", help="Optional path to alt-solution source for token Jaccard check.")
    p_vc.add_argument("--max-jaccard", type=float, default=0.35, help="Strict upper bound for oracle vs alt token Jaccard (default: 0.35).")
    p_vc.add_argument("--format", choices=["terminal", "json"], default="terminal")
    p_vc.add_argument("--out", help="Optional output file path.")
    p_vc.set_defaults(func=_cmd_verify_crucible)

    p_lb = sub.add_parser("leaderboard", help="Rank multi-agent / cross-harness results by pass rate, rewrite churn, and cost per solved stage.")
    p_lb.add_argument("input", help="Path to JSON file containing entries list or {\"entries\": [...]}.")
    p_lb.add_argument("--title", default="RelayBench Multi-Agent Handoff Leaderboard")
    p_lb.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_lb.add_argument("--out", help="Optional output file path.")
    p_lb.set_defaults(func=_cmd_leaderboard)

    p_in = sub.add_parser("intent", help="Pre-edit semantic intent coordination and post-edit AST scope verification.")
    in_sub = p_in.add_subparsers(dest="intent_cmd", required=True)

    p_id = in_sub.add_parser("declare", help="Declare an agent's intended file/symbol edits.")
    p_id.add_argument("--agent", required=True)
    p_id.add_argument("--stage", default="default")
    p_id.add_argument("--machine", default="local")
    p_id.add_argument("--summary", default="")
    p_id.add_argument("--target", action="append", required=True, help="Target spec file.py::Symbol=read|extend|modify|replace|delete")
    p_id.add_argument("--ttl-sec", type=int, default=7200)
    p_id.add_argument("--store", help="Path to SQLite intent ledger (default: .git/relay-intent.db).")
    p_id.set_defaults(func=_cmd_intent)

    p_ic = in_sub.add_parser("check", help="Detect semantic intent collisions across active agents.")
    p_ic.add_argument("--store", help="Path to SQLite intent ledger.")
    p_ic.add_argument("--fail-on", choices=["none", "critical", "high"], default="none")
    p_ic.add_argument("--json", action="store_true")
    p_ic.set_defaults(func=_cmd_intent)

    p_iv = in_sub.add_parser("verify-scope", help="Verify actual Python AST edits are covered by declared intent.")
    p_iv.add_argument("--agent", required=True)
    p_iv.add_argument("--root", default=".")
    p_iv.add_argument("--base-ref", default="HEAD")
    p_iv.add_argument("--store", help="Path to SQLite intent ledger.")
    p_iv.add_argument("--json", action="store_true")
    p_iv.set_defaults(func=_cmd_intent)

    p_is = in_sub.add_parser("sync", help="Export or import a zero-source SHA-256 intent sync bundle.")
    p_is.add_argument("--export", dest="export_path", help="Export bundle JSON path.")
    p_is.add_argument("--import", dest="import_path", help="Import bundle JSON path.")
    p_is.add_argument("--store", help="Path to SQLite intent ledger.")
    p_is.set_defaults(func=_cmd_intent)

    p_il = in_sub.add_parser("list", help="List declared intent plans.")
    p_il.add_argument("--all", action="store_true", help="Include expired/inactive plans.")
    p_il.add_argument("--store", help="Path to SQLite intent ledger.")
    p_il.set_defaults(func=_cmd_intent)

    p_ix = in_sub.add_parser("clear", help="Clear declared intent plans.")
    p_ix.add_argument("--agent", help="Only clear plans for this agent ID.")
    p_ix.add_argument("--store", help="Path to SQLite intent ledger.")
    p_ix.set_defaults(func=_cmd_intent)

    return parser


def _cmd_intent(args: argparse.Namespace) -> int:
    store = Path(args.store) if getattr(args, "store", None) else resolve_default_store()
    ledger = IntentLedger(store)
    sub = args.intent_cmd
    if sub == "declare":
        targets = [SymbolTarget.from_spec(t) for t in args.target]
        plan = ledger.declare_plan(
            agent_id=args.agent,
            stage_id=args.stage,
            machine_id=args.machine,
            summary=args.summary or "",
            targets=targets,
            ttl_sec=args.ttl_sec,
        )
        _emit_output(json.dumps(plan.to_dict(), indent=2), None)
        return 0
    if sub == "check":
        conflicts = ledger.detect_conflicts()
        payload = {"ok": len(conflicts) == 0, "conflict_count": len(conflicts), "conflicts": conflicts}
        if args.json:
            _emit_output(json.dumps(payload, indent=2), None)
        else:
            if not conflicts:
                _emit_output("RELAYBENCH   Intent check: CLEAN (0 semantic conflicts)", None)
            else:
                lines = [f"RELAYBENCH   Intent check: {len(conflicts)} conflict(s)"]
                for c in conflicts:
                    lines.append(f"  [{c['severity']}] {c['kind']} on {c['file_path']}::{c['symbol_name']}")
                _emit_output("\n".join(lines), None)
        if args.fail_on == "critical" and any(c["severity"] == "CRITICAL" for c in conflicts):
            return 1
        if args.fail_on == "high" and conflicts:
            return 1
        return 0
    if sub == "verify-scope":
        report = verify_declared_scope(ledger, args.agent, Path(args.root), base_ref=args.base_ref)
        if args.json:
            _emit_output(json.dumps(report, indent=2), None)
        else:
            status = "PASS" if report["ok"] else "FAIL"
            lines = [f"RELAYBENCH   Scope check for {args.agent}: {status} ({report['checked_symbols']} symbol(s) checked)"]
            for u in report["undeclared_edits"]:
                lines.append(f"  [HIGH] undeclared_edit ({u['change']}) on {u['file_path']}::{u['symbol_name']}")
            _emit_output("\n".join(lines), None)
        return 0 if report["ok"] else 1
    if sub == "sync":
        if bool(args.export_path) == bool(args.import_path):
            raise ValueError("Specify exactly one of --export or --import")
        if args.export_path:
            bundle = ledger.export_sync_bundle()
            Path(args.export_path).write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")
            _emit_output(json.dumps({"exported": bundle["plan_count"], "out": args.export_path, "bundle_sha256": bundle["bundle_sha256"]}), None)
            return 0
        raw = json.loads(Path(args.import_path).read_text(encoding="utf-8"))
        res = ledger.import_sync_bundle(raw)
        _emit_output(json.dumps(res), None)
        return 0
    if sub == "list":
        plans = [p.to_dict() for p in ledger.list_plans(active_only=not args.all)]
        _emit_output(json.dumps({"plans": plans}, indent=2), None)
        return 0
    if sub == "clear":
        removed = ledger.clear_plans(agent_id=args.agent)
        _emit_output(json.dumps({"removed": removed}), None)
        return 0
    raise ValueError(f"Unknown intent subcommand: {sub}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
