"""Exercise the real HTTP transport without downloading weights or calling a cloud API."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from tbench_relay.cli import main
from tbench_relay.eval import run_evaluation
from tbench_relay.magrpo import export_magrpo_jsonl
from tbench_relay.providers import openai_compat
from tbench_relay.providers.openrouter import OpenRouterError

MODEL = "Qwen:7b"


@pytest.fixture
def endpoint(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    requests = []
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            payload = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            requests.append((self.path, self.headers.get("Authorization"), json.loads(payload or b"null")))
            status, body = replies.pop(0) if replies else (400, {})
            self.send_response(status)
            self.send_header("Retry-After", "0")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        do_GET = do_POST = respond

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/", requests, replies
        finally:
            server.shutdown()
            thread.join()


def completion(model):
    text = "=== FILE: HANDOFF.md ===\nNext steps\n=== END FILE ===\n"
    return 200, {
        "model": model,
        "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
        "choices": [{"finish_reason": "stop", "message": {"content": text}}],
    }


def test_retry_and_export(endpoint, tmp_path: Path, monkeypatch):
    url, requests, replies = endpoint
    monkeypatch.setenv("OPENROUTER_API_KEY", "must-not-leak")
    replies.extend([(200, {"data": [{"id": MODEL}]}), (429, {})] + [completion(MODEL)] * 3)
    report = tmp_path / "run.json"
    export = tmp_path / "rollouts.jsonl"
    assert main([
        "eval", "--suite", "ledger-settlement-relay", "--driver", "openai-compat",
        "--base-url", url, "--chain", MODEL, "--out", str(report),
    ]) == 0
    execution = json.loads(report.read_text())["execution"]
    assert execution["catalog_preflight_checked"]
    assert not execution["leaderboard_eligible"]
    assert not execution["accounting_complete"]
    assert main(["magrpo-export", "--input", str(report), "--out", str(export)]) == 0
    row, = [json.loads(line) for line in export.read_text().splitlines()]
    assert row["driver"] == "openai-compat"
    assert row["provenance"] == "unverified_local"
    assert row["legs"]
    assert requests[0] == ("/v1/models", None, None)
    assert len(requests) == len(row["legs"]) + 2
    assert requests[1] == requests[2]
    for path, auth, payload in requests[1:]:
        assert path == "/v1/chat/completions"
        assert auth is None
        assert payload["model"] == MODEL
        assert "usage" not in payload
    for leg in row["legs"]:
        assert leg["stage_ok"], leg
        assert leg["total_tokens"] == 12
        assert leg["identity"] == {
            "driver": "openai-compat", "identity_verified": True,
            "requested_model": MODEL, "resolved_model": MODEL, "returned_model": MODEL,
        }


def test_catalog_mismatch_stops_before_post(endpoint):
    url, requests, replies = endpoint
    replies.append((200, {"data": [{"id": MODEL.lower()}]}))
    with pytest.raises(ValueError, match="Exact model ID"):
        run_evaluation(driver="openai-compat", chain=[MODEL], base_url=url)
    assert requests == [("/v1/models", None, None)]


@pytest.mark.parametrize("returned", [None, MODEL.lower(), MODEL + " "])
def test_wrong_completion_cannot_write(endpoint, tmp_path, returned):
    url, requests, replies = endpoint
    replies.append(completion(returned))
    with pytest.raises(OpenRouterError) as error:
        openai_compat.run_stage(url, MODEL, "edit", tmp_path, [], None)
    assert error.value.error_code == "MODEL_MISMATCH"
    assert error.value.returned_model == returned
    assert not (tmp_path / "HANDOFF.md").exists()
    assert len(requests) == 1


def test_preflight_is_mandatory():
    with pytest.raises(ValueError, match="--base-url"):
        run_evaluation(driver="openai-compat")
    with pytest.raises(ValueError, match="requires preflight"):
        run_evaluation(driver="openai-compat", base_url="http://localhost/v1", skip_preflight=True)


def test_mismatch_retains_failed_identity_in_export(endpoint, tmp_path):
    url, _, replies = endpoint
    replies.extend([(200, {"data": [{"id": MODEL}]})] + [completion("wrong")] * 3)
    report = run_evaluation(
        suite_selectors=["ledger-settlement-relay"], driver="openai-compat", chain=[MODEL], base_url=url,
    )
    assert not report["execution"]["all_identities_verified"]
    assert not report["execution"]["all_stages_executed_ok"]
    export = tmp_path / "failed.jsonl"
    export_magrpo_jsonl(report, export)
    leg = json.loads(export.read_text())["legs"][0]
    assert not leg["stage_ok"]
    assert leg["error_code"] == "MODEL_MISMATCH"
    assert leg["identity"]["returned_model"] == "wrong"
    assert not leg["identity"]["identity_verified"]


@pytest.mark.parametrize(
    ("text", "expected_code"),
    [
        pytest.param("I would start with the ledger.", "EDIT_PROTOCOL_ERROR", id="prose"),
        pytest.param("```python\nprint('hello')\n```", "EDIT_PROTOCOL_ERROR", id="markdown"),
        pytest.param("=== FILE: HANDOFF.md ===\nunfinished", "TRUNCATED_RESPONSE", id="unclosed"),
    ],
)
def test_invalid_edits_are_rejected(endpoint, tmp_path, text, expected_code):
    url, requests, replies = endpoint
    status, body = completion(MODEL)
    body["choices"][0]["message"]["content"] = text
    replies.append((status, body))

    with pytest.raises(OpenRouterError) as error:
        openai_compat.run_stage(url, MODEL, "edit", tmp_path, [], None)

    assert error.value.error_code == expected_code
    assert error.value.returned_model == MODEL
    assert error.value.accounting["total_tokens"] == 12
    assert not list(tmp_path.iterdir())
    assert len(requests) == 1
