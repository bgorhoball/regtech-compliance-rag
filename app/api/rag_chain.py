import atexit
import shutil, os
import logging
import tempfile
from dataclasses import dataclass, field

from langchain_chroma import Chroma
from langchain_google_genai import GoogleGenerativeAIEmbeddings, ChatGoogleGenerativeAI
from langchain_core.prompts import ChatPromptTemplate
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

CHROMA_SOURCE = ".chroma"
CHROMA_RUNTIME = "/tmp/chroma"

SCORE_THRESHOLD = 0.24        # Initial value; see ADR-011

# Generation settings, kept in one place so logs and the eval can record what produced an answer.
# Chosen 2026-11-15 after gemini-2.5-flash was deprecated (its requests route to
# gemini-3.5-flash-lite from 1 Dec 2026). Same five retrieved chunks for every candidate:
#   gemini-3.5-flash-lite  ~1 s, but refused "What is customer due diligence?" 2/2 from context
#                          that Hydrogen answered; the library also drops temperature for it.
#   gemini-4-hydrogen      refused the FinCEN near-miss 9/9 and answered known-good 5/5.
#                          thinking_level "low" cut time to first word from ~5-9 s to ~2-3 s
#                          with the same refusals and answers.
LLM_MODEL = "gemini-4-hydrogen"
# 0 and 1.0 gave identical refusals on Hydrogen. 1.0 is Google's guidance for current models,
# which warns that lower values can cause loops (library docs). On gemini-2.5-flash, 0 was used.
LLM_TEMPERATURE = 1.0
LLM_THINKING_LEVEL = "low"
# The library default is 6 retries: on a 20-requests-a-day quota a 429 would be retried six
# times before the user saw the error event. 2 = the first attempt plus one retry, which also
# covers the occasional 503 "high demand" seen during the comparison.
LLM_MAX_RETRIES = 2
REFUSAL_MESSAGE = "The provided documents don't contain enough information to answer this."
GROUNDED_SYSTEM_PROMPT = """
You are a compliance research assistant. 
Answer ONLY using the context provided below.
<rules>
Strictly answer the user's question using only the provided context.
Respond with exactly "The provided documents don't contain enough information to answer this." if the answer is not contained within the context.
Do NOT include source names or page numbers in your answer. 
Citations are handled separately by the system.
</rules>
<context>
{context}
</context>
""" 
@dataclass
class RAGResponse:
    """Unified return type for both refused and answered paths."""
    answer: str
    refused: bool
    top_score: float
    citations: list[str] = field(default_factory=list)
    results: list = field(default_factory=list)
    refusal_reason: str | None = None      # "score_gate" | "no_results" | None


def _runtime_copy(source: str) -> str:
    """Return a private, writable copy of the vector store at `source`.

    Chroma rewrites files in its directory even for read-only queries (ADR-016), so the
    committed store is never opened directly. Locally that used to leave .chroma/ modified
    in git after any script that merely read it.
    """
    if "AWS_LAMBDA_FUNCTION_NAME" in os.environ:
        # Fixed path, so warm containers reuse the copy. Copy under a temporary name and
        # rename it into place: an init that times out mid-copy (ADR-020) must not leave
        # a partial directory that the retried init would trust.
        runtime = CHROMA_RUNTIME
        if not os.path.exists(runtime):
            staging = tempfile.mkdtemp(prefix="chroma-", dir=os.path.dirname(runtime))
            shutil.copytree(source, staging, dirs_exist_ok=True)
            try:
                os.replace(staging, runtime)
            except OSError:
                # Another init finished first; use its copy.
                shutil.rmtree(staging, ignore_errors=True)
    else:
        # Local runs: a fresh copy per process, removed on exit.
        runtime = tempfile.mkdtemp(prefix="regtech-chroma-")
        shutil.copytree(source, runtime, dirs_exist_ok=True)
        atexit.register(shutil.rmtree, runtime, ignore_errors=True)

    # Fail loudly: Chroma would silently create an empty store at a wrong path,
    # and every query would then be refused with "no_results".
    if not os.path.exists(os.path.join(runtime, "chroma.sqlite3")):
        raise RuntimeError(f"Vector store copy at {runtime} is missing chroma.sqlite3")
    return runtime


def load_vectorstore(persist_dir=CHROMA_SOURCE):
    """Open a private copy of the store at `persist_dir`; the original is never written to."""
    embeddings = GoogleGenerativeAIEmbeddings(
        model="models/gemini-embedding-001",
        output_dimensionality=768
    )
    return Chroma(persist_directory=_runtime_copy(persist_dir), embedding_function=embeddings)


def build_llm() -> ChatGoogleGenerativeAI:
    """The chat model used for answers, with the settings above."""
    return ChatGoogleGenerativeAI(
        model=LLM_MODEL,
        temperature=LLM_TEMPERATURE,
        thinking_level=LLM_THINKING_LEVEL,
        max_retries=LLM_MAX_RETRIES,
    )


def retrieve(vs, query: str, k: int = 5):
    """Return top-k (Document, score) pairs; lower score = more similar (ADR-009, ADR-010)."""
    return vs.similarity_search_with_score(query, k=k)

def format_context(results) -> str:
    """Join chunks into one context string, each prefixed with source and page_label (page is 0-based; see ADR-006)."""
    parts = []
    for doc, score in results:
        source = os.path.basename(doc.metadata.get("source", "unknown"))
        page = doc.metadata.get("page_label", "?")
        parts.append(f"[Source: {source}, Page {page}]\n{doc.page_content}")
    return "\n\n---\n\n".join(parts)


def build_grounded_prompt() -> ChatPromptTemplate:
    """Prompt-level grounding (ADR-012). Not sufficient alone; should_refuse is the hard gate (ADR-003)."""
    return ChatPromptTemplate.from_messages([
        ("system", GROUNDED_SYSTEM_PROMPT), 
        ("human", "{question}")
    ])

def should_refuse(results, threshold: float = SCORE_THRESHOLD) -> tuple[bool, str | None]:
    """Score gate checked before calling the LLM. Results are sorted ascending, so results[0] is the best match."""
    if not results: return True, "no_results"
    top_score = results[0][1]
    if top_score > threshold: return True, "score_gate"
    return False, None

def render_citations(results) -> list[str]:
    """Deterministic citations from metadata, not the LLM (ADR-003).
    Uses page_label (not page, ADR-006) and the source basename; dedups while keeping relevance order."""
    citations = []
    for doc, score in results:
        source = os.path.basename(doc.metadata.get("source", "unknown"))
        page = doc.metadata.get("page_label", "?")
        citation = f"{source} p.{page}"
        citations.append(citation)
    return list(dict.fromkeys(citations))

def answer_query(query: str, vs, llm, k: int = 5, threshold: float = SCORE_THRESHOLD) -> RAGResponse:
    """Retrieve, gate, then call the LLM; returns raw results and scores for threshold tuning (ADR-011)."""
    results = retrieve(vs, query, k)
    top_score = results[0][1] if results else float("inf")

    refused, reason = should_refuse(results, threshold)
    if refused:
        logger.info(
            f"REFUSED | reason={reason} | query={query!r} | "
            f"top_score={top_score:.4f} | threshold={threshold}"
        )
        return RAGResponse(
            answer=REFUSAL_MESSAGE, 
            refused=True,
            top_score=top_score, 
            citations=[], 
            results=results,
            refusal_reason=reason
        )

    context = format_context(results)
    prompt = build_grounded_prompt()

    chain = prompt | llm
    response = chain.invoke({"context": context, "question": query})
    answer = str(response.text)   # list content on Gemini 3+; see main.py
    cleaned_response = answer.strip().lower().rstrip(".")
    cleaned_refusal = REFUSAL_MESSAGE.strip().lower().rstrip(".")
    if cleaned_response == cleaned_refusal:
        return RAGResponse(
            answer=REFUSAL_MESSAGE,
            refused=True,
            top_score=top_score,
            citations=[],
            results=results,
            refusal_reason="refusal_message"
        )

    return RAGResponse(
        answer=answer,
        refused=False,
        top_score=top_score,
        citations=render_citations(results),
        results=results,
    )


if __name__ == "__main__":
    vs = load_vectorstore()
    edge_queries = [
        "Do I need to verify a customer's residential address?",
        "What happens if a customer refuses to provide identification?",
        "When can simplified due diligence be applied?",
    ]
    for q in edge_queries:
        results = retrieve(vs, q, 5)
        print(f"{results[0][1]:.4f} | {q}")
