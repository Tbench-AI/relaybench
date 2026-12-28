"""Offline report checks using demo data and controlled variations."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from tbench_relay.cli import main
from tbench_relay.report import (
    _chart_data,
    _charts,
    _frontier,
    build_comparison,
    load_run_source,
    render_comparison_html,
)


def test_svg_cli(tmp_path: Path):
    path = tmp_path / "report.html"
    assert main(["report", "demo:candidate", "--base", "demo:base", "--format", "html", "--out", str(path)]) == 0
    page = path.read_text(encoding="utf8")
    charts = re.findall(r"<svg.*?</svg>", page, re.DOTALL)
    assert len(charts) == 2
    for chart in charts:
        root = ET.fromstring(chart)
        assert root.attrib["role"] == "img" and root.find("title") is not None
    assert "7/9" in charts[1] and "4/9" in charts[1]
    assert "$0.3233" in charts[0] and "$0.3600" in charts[0]
    assert "77.8%" in charts[0] and "44.4%" in charts[0]
    assert all(x not in page.lower() for x in ("<script", "http:", "https:", "<iframe"))


def test_chart_dominance_and_ties():
    assert _frontier([(0.2, 0.7), (0.4, 0.6)]) == [0]
    assert _frontier([(0.2, 0.7), (0.4, 0.8)]) == [0, 1]
    assert _frontier([(0.3, 0.6), (0.3, 0.6)]) == [0, 1]
    assert _frontier([(0.3, 0.6), (0.3, 0.9)]) == [1]


def test_prefix_and_missing_trials():
    run, _ = load_run_source("demo:candidate")
    data = _chart_data(run)
    assert data["retained"] == [9, 7, 7]
    run["tasks"][0]["trials"][0]["legs"][0]["grader_ok"] = False
    assert _chart_data(run)["retained"] == [8, 6, 6]
    run["tasks"][1]["trials"][0].pop("legs")
    assert _chart_data(run)["retained"] == []
    run["tasks"][1]["trials"].clear()
    assert not _chart_data(run)


def test_single_run_and_mismatched_suites(tmp_path: Path):
    run, _ = load_run_source("demo:candidate")
    path = tmp_path / "demo.json"
    html = tmp_path / "test.html"
    run["tasks"][0]["slug"] = "different-suite"
    for t in run["tasks"]:
        for r in t["trials"]:
            r["cost_usd"] = 0
    path.write_text(json.dumps(run))
    assert main(["report", str(path), "--format", "html", "--out", str(html)]) == 0
    assert "$0.0000" in html.read_text() and 'cx="nan"' not in html.read_text()
    assert main(["report", str(path), "--base", "demo:base", "--format", "html", "--out", str(html)]) == 0
    assert "Different suite or trial counts" in html.read_text()


def test_untracked_spend_keeps_retention_without_claiming_free_inference():
    run, _ = load_run_source("demo:candidate")
    run["execution"].update(driver_actual="openai-compat", accounting_complete=False)
    for task in run["tasks"]:
        for trial in task["trials"]:
            trial["cost_usd"] = 0.0
    page = render_comparison_html(build_comparison(run), candidate=run)
    assert "Untracked" in page
    assert "Full-score retention" in page
    assert "incomplete" in page
    assert "<circle" not in page and "$0.0000" not in page


def test_missing_cost_and_unequal_depths_are_handled_independently():
    run, _ = load_run_source("demo:candidate")
    trial = run["tasks"][0]["trials"][0]
    for missing in [None, -1.0, float("nan")]:
        trial["cost_usd"] = missing
        html = _charts(run, None)
        assert "Full-score retention" in html and "<circle" not in html
    trial["cost_usd"] = 0.0
    trial["legs"].pop()
    html = _charts(run, None)
    assert "Full-score retention" not in html and "<circle" in html
