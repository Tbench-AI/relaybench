"""Tests for `relaybench suite-stats` structural telemetry reporter."""

from __future__ import annotations

import json
from pathlib import Path

from tbench_relay.cli import main as relay_main
from tbench_relay.suite_stats import build_suite_stats_report, render_suite_stats_markdown


def test_suite_stats_reports_all_packaged_suites_and_topologies(tmp_path: Path) -> None:
    rep = build_suite_stats_report()
    assert rep["total_suites"] >= 5
    assert rep["total_stages"] >= 15
    assert "multi_repo" in rep["by_topology"]

    md = render_suite_stats_markdown(rep)
    assert "microservice-schema-relay" in md

    out_json = tmp_path / "stats.json"
    assert relay_main(["suite-stats", "--format", "json", "--out", str(out_json)]) == 0
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert loaded["total_suites"] == rep["total_suites"]
