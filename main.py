import os
import json
import logging
import hmac
import uuid
from importlib.metadata import version as package_version
from app.config import configure_api_key
configure_api_key()
from fastapi import FastAPI, Query, Header, HTTPException, Depends
from fastapi.responses import StreamingResponse
from app.api.rag_chain import (
    load_vectorstore, retrieve, should_refuse, format_context,
    build_grounded_prompt, render_citations, build_llm,
    REFUSAL_MESSAGE, SCORE_THRESHOLD, LLM_MODEL, LLM_TEMPERATURE, LLM_THINKING_LEVEL
)

DEMO_TOKEN = os.getenv("DEMO_TOKEN")

def require_token(x_demo_token: str | None = Header(default=None)):
    if not DEMO_TOKEN:
        raise HTTPException(status_code=503, detail="Service not configured")
    if not x_demo_token or not hmac.compare_digest(
        x_demo_token.encode(), DEMO_TOKEN.encode()
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing token")

app = FastAPI()
logging.basicConfig(level=logging.INFO) 
logger = logging.getLogger(__name__)

# Load once per cold start (module level, benefits from Lambda init CPU burst)
vs = load_vectorstore()
llm = build_llm()
# Library versions are logged because they change behaviour: the deployed image installs
# unpinned requirements, and two local venvs had different langchain-google-genai versions.
logger.info(
    f"LLM | model={LLM_MODEL} | temperature={LLM_TEMPERATURE} | thinking={LLM_THINKING_LEVEL} "
    f"| langchain-google-genai={package_version('langchain-google-genai')} "
    f"| langchain-core={package_version('langchain-core')}"
)

@app.get("/")
def root():
    return {"service": "regtech-compliance-rag"}

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/verify", dependencies=[Depends(require_token)])
def verify():
    return {"ok": True}

GENERIC_ERROR = "The request could not be completed. Please try again."


def sse(event: str, data: dict) -> str:
    """Format one Server-Sent Event.

    A blank line (\\n\\n) ends the message. The payload is JSON-encoded so that newlines
    inside an answer cannot break that framing (ADR-019).
    """
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@app.get("/query", dependencies=[Depends(require_token)])
async def query(q: str = Query(..., min_length=3, max_length=500)):
    request_id = uuid.uuid4().hex[:8]

    async def gen():
        # The 200 response has already started by the time this generator runs, so a failure
        # at any stage can only reach the client as an SSE event. Everything is inside one
        # try, and the stream always ends with exactly one `done` or `error` (ADR-019).
        stage = "retrieval"
        try:
            results = retrieve(vs, q, k=5)
            top_score = results[0][1] if results else float("inf")
            refused, reason = should_refuse(results)

            if refused:
                logger.info(f"REFUSED | request_id={request_id} | reason={reason} | top_score={top_score:.4f}")
                yield sse("token", {"text": REFUSAL_MESSAGE})
                yield sse("done", {"refused": True, "citations": []})
                return

            stage = "generation"
            chain = build_grounded_prompt() | llm
            full = ""
            async for chunk in chain.astream({"context": format_context(results), "question": q}):
                # Gemini 3+ streams content as a list of typed blocks, not a string, and
                # `full += chunk.content` raised TypeError on every call (fable 1.2b run).
                # `.text` joins the "text" blocks for either shape and drops the rest, such as
                # thinking blocks, so model reasoning never reaches the user.
                text = str(chunk.text)
                if not text:
                    continue
                full += text
                yield sse("token", {"text": text})

            stage = "citations"
            is_refusal = full.strip().lower().rstrip(".") == REFUSAL_MESSAGE.strip().lower().rstrip(".")
            yield sse("done", {"refused": is_refusal, "citations": [] if is_refusal else render_citations(results)})
        except Exception:
            # Exception details stay in the log. The client gets a generic message and the
            # request id, which is enough to find this log line.
            logger.exception(f"STREAM_FAILED | request_id={request_id} | stage={stage}")
            yield sse("error", {"message": GENERIC_ERROR, "request_id": request_id})

    return StreamingResponse(gen(), media_type="text/event-stream")
