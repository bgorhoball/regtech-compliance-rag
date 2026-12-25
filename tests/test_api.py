"""POST /query through the real FastAPI app, with retrieval and the model faked."""
import json
import logging

import pytest
from conftest import FakeLLM, make_results
from fastapi.testclient import TestClient

import main

QUESTION = "What is customer due diligence for account Zebra-7781?"
HEADERS = {"X-Demo-Token": "test-token"}
client = TestClient(main.app)


@pytest.fixture
def ask(monkeypatch):
    """ask(results, llm) -> (events, raw body). `results` may be an exception to raise."""
    def _ask(results, llm=None):
        def retrieve(vs, q, k):
            if isinstance(results, Exception):
                raise results
            return results

        monkeypatch.setattr(main, "retrieve", retrieve)
        monkeypatch.setattr(main, "llm", (llm or FakeLLM()).runnable())
        response = client.post("/query", json={"question": QUESTION}, headers=HEADERS)
        assert response.status_code == 200
        events = []
        for block in response.text.strip().split("\n\n"):
            event, data = block.split("\n")
            events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
        # The contract with the frontend: exactly one terminal event, and it is last.
        names = [name for name, _ in events]
        assert names[-1] in ("done", "error")
        assert sum(name in ("done", "error") for name in names) == 1
        return events, response.text

    return _ask


def answer_text(events):
    return "".join(data["text"] for name, data in events if name == "token")


def test_answer_streams_tokens_then_citations(ask):
    events, _ = ask(make_results(0.19, 0.20), FakeLLM("CDD ", "", "means\n\nX."))
    assert answer_text(events) == "CDD means\n\nX."
    assert events[-1] == ("done", {"refused": False, "citations": ["AML-2.pdf p.19", "AML-2.pdf p.12"]})


def test_block_content_is_read_and_thinking_is_dropped(ask):
    """Gemini 3+ streams a list of blocks instead of a string."""
    events, raw = ask(make_results(0.19), FakeLLM(
        [{"type": "thinking", "thinking": "SECRET-REASONING"}],
        [{"type": "text", "text": "CDD "}],
        [{"type": "text", "text": "means X."}],
    ))
    assert answer_text(events) == "CDD means X."
    assert "SECRET-REASONING" not in raw


@pytest.mark.parametrize("results", [make_results(0.31), []])
def test_gate_refusal_never_calls_the_model(ask, results):
    llm = FakeLLM("should not be used")
    events, _ = ask(results, llm)
    assert events == [("token", {"text": main.REFUSAL_MESSAGE}), ("done", {"refused": True, "citations": []})]
    assert llm.prompts == []


def test_model_refusal_has_no_citations(ask):
    events, _ = ask(make_results(0.206), FakeLLM(main.REFUSAL_MESSAGE[:20], main.REFUSAL_MESSAGE[20:]))
    assert events[-1] == ("done", {"refused": True, "citations": []})


@pytest.mark.parametrize("results, llm, stage", [
    (TimeoutError("SECRET-DETAIL"), None, "retrieval"),
    (make_results(0.19), FakeLLM("partial", error=RuntimeError("SECRET-DETAIL")), "generation"),
])
def test_failure_sends_a_generic_error_that_matches_the_log(ask, caplog, results, llm, stage):
    events, raw = ask(results, llm)
    name, data = events[-1]
    assert (name, data["message"]) == ("error", main.GENERIC_ERROR)
    assert "SECRET-DETAIL" not in raw
    assert f"STREAM_FAILED | request_id={data['request_id']} | stage={stage}" in caplog.text


@pytest.mark.parametrize("results, llm, outcome", [
    (make_results(0.19), FakeLLM("CDD means X."), "answered"),
    (make_results(0.206), FakeLLM(main.REFUSAL_MESSAGE), "refused_by_model"),
    (make_results(0.31), None, "refused_score_gate"),
    ([], None, "refused_no_results"),
    (TimeoutError("x"), None, "error_retrieval"),
])
def test_each_request_logs_one_line_without_the_question(ask, caplog, results, llm, outcome):
    caplog.set_level(logging.INFO)
    ask(results, llm)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("QUERY |")]
    assert len(lines) == 1
    assert f"outcome={outcome} |" in lines[0]
    assert "Zebra-7781" not in caplog.text


def test_question_in_the_url_is_not_accepted():
    assert client.get("/query", params={"q": QUESTION}, headers=HEADERS).status_code == 405


@pytest.mark.parametrize("body", [{}, {"question": "ab"}, {"question": "x" * 501}])
def test_invalid_body_is_rejected(body):
    assert client.post("/query", json=body, headers=HEADERS).status_code == 422


@pytest.mark.parametrize("headers", [{}, {"X-Demo-Token": "wrong"}])
def test_wrong_or_missing_token_is_rejected(headers):
    assert client.post("/query", json={"question": QUESTION}, headers=headers).status_code == 401
    assert client.get("/verify", headers=headers).status_code == 401


def test_unset_demo_token_fails_closed(monkeypatch):
    monkeypatch.setattr(main, "DEMO_TOKEN", None)
    assert client.get("/verify", headers=HEADERS).status_code == 503


def test_health_needs_no_token():
    assert client.get("/health").status_code == 200
