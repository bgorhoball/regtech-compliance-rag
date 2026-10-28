import os
import json
import logging
import hmac
from app.config import configure_api_key
configure_api_key()
from fastapi import FastAPI, Query, Header, HTTPException, Depends
from fastapi.responses import StreamingResponse
from app.api.rag_chain import (
    load_vectorstore, retrieve, should_refuse, format_context,
    build_grounded_prompt, render_citations, REFUSAL_MESSAGE, SCORE_THRESHOLD
)
from langchain_google_genai import ChatGoogleGenerativeAI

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
llm = ChatGoogleGenerativeAI(model="gemini-2.5-flash")

@app.get("/")
def root():
    return {"service": "regtech-compliance-rag"}

@app.get("/health")
def health():
    return {"ok": True}

@app.get("/verify", dependencies=[Depends(require_token)])
def verify():
    return {"ok": True}

@app.get("/query", dependencies=[Depends(require_token)])
async def query(q: str = Query(..., min_length=3, max_length=500)):
    async def gen():
        results = retrieve(vs, q, k=5)
        top_score = results[0][1] if results else float("inf")
        refused, reason = should_refuse(results)

        if refused:
            logger.info(f"REFUSED | reason={reason} | top_score={top_score:.4f}")
            # \n\n is for SSE (Server-Sent Events) to indicate the end of a message
            #  done is for the client to know that the stream has ended
            yield f"event: token\ndata: {json.dumps({'text': REFUSAL_MESSAGE})}\n\n"
            yield f"event: done\ndata: {json.dumps({'refused': True, 'citations': []})}\n\n"
            return
        
        chain = build_grounded_prompt() | llm
        full = ""
        try:
            async for chunk in chain.astream({"context": format_context(results), "question": q}):
                if not chunk.content:
                    continue
                full += chunk.content
                yield f"event: token\ndata: {json.dumps({'text': chunk.content})}\n\n"
        except Exception:
            logger.exception("stream failed")
            yield f"event: error\ndata: {json.dumps({'message': 'Generation failed'})}\n\n"
            return

        is_refusal = full.strip().lower().rstrip(".") == REFUSAL_MESSAGE.strip().lower().rstrip(".")
        yield f"event: done\ndata: {json.dumps({'refused': is_refusal, 'citations': [] if is_refusal else render_citations(results)})}\n\n"
    
    return StreamingResponse(gen(), media_type="text/event-stream")
