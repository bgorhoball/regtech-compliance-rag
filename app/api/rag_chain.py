import shutil, os
import logging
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


def load_vectorstore(persist_dir=CHROMA_SOURCE):
    # Warm containers may already have the copy; don't copy again
    if "AWS_LAMBDA_FUNCTION_NAME" in os.environ:
        if not os.path.exists(CHROMA_RUNTIME):
            shutil.copytree(CHROMA_SOURCE, CHROMA_RUNTIME)
        persist_dir = CHROMA_RUNTIME
    embeddings = GoogleGenerativeAIEmbeddings(
        model="models/gemini-embedding-001",
        output_dimensionality=768
    )
    return Chroma(persist_directory=persist_dir, embedding_function=embeddings)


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
    cleaned_response = response.content.strip().lower().rstrip(".")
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
        answer=response.content,
        refused=False,
        top_score=top_score,
        citations=render_citations(results),
        results=results,
    )


if __name__ == "__main__":
    vs = load_vectorstore()
    llm = ChatGoogleGenerativeAI(model="gemini-2.5-flash")
    edge_queries = [
        "Do I need to verify a customer's residential address?",
        "What happens if a customer refuses to provide identification?",
        "When can simplified due diligence be applied?",
    ]
    for q in edge_queries:
        results = retrieve(vs, q, 5)
        print(f"{results[0][1]:.4f} | {q}")
