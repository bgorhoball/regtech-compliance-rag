"""Gate, citations, refusal detection and the private copy of the vector store."""
import os

import pytest
from conftest import FakeLLM, make_results
from langchain_core.documents import Document

from app.api import rag_chain as rag


class FakeStore:
    def __init__(self, results):
        self.results = results

    def similarity_search_with_score(self, query, k):
        return self.results[:k]


# --- score gate: lower score = closer; refuse only ABOVE the threshold (ADR-009, ADR-011) ---

@pytest.mark.parametrize("score, refused", [
    (0.0, False),
    (rag.SCORE_THRESHOLD - 0.0001, False),
    (rag.SCORE_THRESHOLD, False),
    (rag.SCORE_THRESHOLD + 0.0001, True),
    (1.0, True),
])
def test_gate_direction_and_boundary(score, refused):
    assert rag.should_refuse(make_results(score)) == (refused, "score_gate" if refused else None)


def test_gate_refuses_when_nothing_is_retrieved():
    assert rag.should_refuse([]) == (True, "no_results")


def test_gate_uses_the_best_match_only():
    assert rag.should_refuse(make_results(0.1, 0.9)) == (False, None)


# --- citations come from metadata, never from the model (ADR-003, ADR-006) ---

def test_citations_are_deduplicated_in_relevance_order():
    def doc(source, page):
        return Document(page_content="x", metadata={"source": source, "page_label": page})

    results = [(doc("data/AML-2.pdf", "19"), 0.1), (doc("data/AML-1.pdf", "3"), 0.2),
               (doc("data/AML-2.pdf", "19"), 0.3)]
    assert rag.render_citations(results) == ["AML-2.pdf p.19", "AML-1.pdf p.3"]


# --- answer_query ---

def test_answer_query_does_not_call_the_model_when_the_gate_refuses():
    llm = FakeLLM("should not be used")
    response = rag.answer_query("What should I eat?", FakeStore(make_results(0.31)), llm.runnable())
    assert (response.refused, response.refusal_reason, response.citations) == (True, "score_gate", [])
    assert llm.prompts == []


def test_answer_query_sends_context_and_question_to_the_model():
    llm = FakeLLM("CDD means ...")
    response = rag.answer_query("What is CDD?", FakeStore(make_results(0.19)), llm.runnable())
    assert (response.refused, response.answer) == (False, "CDD means ...")
    assert response.citations == ["AML-2.pdf p.19"]
    system, human = llm.prompts[0]
    assert "CDD text 0" in system.content
    assert human.content == "What is CDD?"


@pytest.mark.parametrize("text", [
    rag.REFUSAL_MESSAGE, rag.REFUSAL_MESSAGE.upper(), f"  {rag.REFUSAL_MESSAGE.rstrip('.')}\n",
])
def test_answer_query_detects_a_model_refusal(text):
    response = rag.answer_query("FinCEN?", FakeStore(make_results(0.206)), FakeLLM(text).runnable())
    assert (response.refused, response.refusal_reason) == (True, "refusal_message")
    assert response.citations == []


# --- model settings ---

def test_llm_settings_reach_the_client():
    llm = rag.build_llm()
    assert llm.model.endswith(rag.LLM_MODEL)
    assert llm.temperature == rag.LLM_TEMPERATURE
    assert llm.thinking_level == rag.LLM_THINKING_LEVEL
    assert llm.max_retries == rag.LLM_MAX_RETRIES


# --- private copy of the store: the committed one is never written to (ADR-016) ---

@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "chroma.sqlite3").write_bytes(b"original")
    return folder


@pytest.fixture
def lambda_runtime(tmp_path, monkeypatch):
    runtime = tmp_path / "lambda-tmp" / "chroma"
    runtime.parent.mkdir()
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "test")
    monkeypatch.setattr(rag, "CHROMA_RUNTIME", str(runtime))
    return runtime


def test_local_copy_is_separate_from_the_source(source):
    copy = rag._runtime_copy(str(source))
    with open(os.path.join(copy, "chroma.sqlite3"), "wb") as f:
        f.write(b"changed")
    assert (source / "chroma.sqlite3").read_bytes() == b"original"


def test_lambda_copy_is_reused_and_leaves_no_staging_folder(source, lambda_runtime):
    assert rag._runtime_copy(str(source)) == str(lambda_runtime)
    (lambda_runtime / "marker").touch()
    rag._runtime_copy(str(source))
    assert (lambda_runtime / "marker").exists()
    assert os.listdir(lambda_runtime.parent) == ["chroma"]


def test_interrupted_lambda_copy_is_not_trusted(source, lambda_runtime, monkeypatch):
    def interrupted(src, dst, **kwargs):
        raise TimeoutError("init timed out")

    with monkeypatch.context() as m:
        m.setattr(rag.shutil, "copytree", interrupted)
        with pytest.raises(TimeoutError):
            rag._runtime_copy(str(source))
    assert not lambda_runtime.exists()
    rag._runtime_copy(str(source))
    assert (lambda_runtime / "chroma.sqlite3").read_bytes() == b"original"


def test_store_without_a_database_fails_loudly(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(RuntimeError, match="missing chroma.sqlite3"):
        rag._runtime_copy(str(empty))
