# HK AML/CFT Compliance Assistant

A retrieval-augmented question-answering system over Hong Kong anti-money-laundering guidance
(HKMA and SFC), built so that it **refuses rather than guesses**. Answers come only from the source
documents, every answer carries page-level citations taken from document metadata, and off-topic
questions are refused **before the LLM is ever called**.

The API runs on AWS Lambda and streams answers over Server-Sent Events; the frontend is a static page
served by Amazon CloudFront from a private S3 bucket. A live demo is available on request.

[![Demo video (5 min)](https://www.loom.com/v1/videos/cd1a919a83414f15b4247a9d1d4aa519/thumbnail.gif)](https://www.loom.com/share/cd1a919a83414f15b4247a9d1d4aa519)

```
Q: What is customer due diligence?
A: CDD measures include identifying the customer and verifying their identity using documents, data
   or information from a reliable and independent source; ...  (streamed token by token)

Sources:
  HKMA AML/CFT Guideline (AIs)   — p.12, p.19
  SFC AML/CFT Guideline (2023)   — p.32, p.31

Q: What should I eat tonight?
A: The provided documents don't contain enough information to answer this.   (213 ms, no LLM call)
```

---

## Why this exists

General-purpose LLMs are a poor fit for compliance questions: their training data goes out of date, and
when they don't know, they produce a plausible answer with no traceable source. In compliance work an
answer without its source is not usable.

Most RAG prototypes address this only in the prompt ("answer only from the context"). That is a request,
not a guarantee. This project adds a **deterministic control that runs before generation** and measures
where each layer of protection works and where it doesn't.

## How it works

```mermaid
flowchart LR
    Q[Question] --> E[Embed query<br/>gemini-embedding-001]
    E --> R[Retrieve top-5 chunks<br/>ChromaDB]
    R --> G{Score gate<br/>top distance > 0.24?}
    G -- yes --> X[Refuse<br/>no LLM call]
    G -- no --> P[Grounded prompt<br/>context only]
    P --> L[Gemini 2.5 Flash<br/>streamed via SSE]
    L --> D{Model refused?}
    D -- yes --> X2[Refuse<br/>no citations]
    D -- no --> C[Answer + citations<br/>from chunk metadata]
```

1. **Score gate (deterministic).** If even the best-matching chunk is too far from the question, the
   system refuses immediately. No model call, no cost, and a log line recording the score — an audit
   trail rather than a promise.
2. **Grounded prompt (probabilistic).** Questions that pass the gate are answered by the LLM from the
   retrieved context only, with a fixed refusal sentence when the context doesn't contain the answer.
3. **Deterministic citations.** Sources and page numbers are rendered from chunk metadata, never written
   by the model. The model is explicitly told not to cite, because in testing it copied — and could
   mis-copy — source markers into its answers.

## What the measurements showed

These findings come from experiments recorded in [`evidence/`](evidence/) and the
[architecture decision log](docs/ARCHITECTURE_DECISIONS.md).

**1. The gate pays for itself in production.** From Lambda logs:

| Query | Stopped by | Latency | LLM called |
|---|---|---|---|
| "What should I eat tonight" | score gate | **172–213 ms** | no |
| "What are FinCEN's CDD requirements for US banks?" | grounded prompt | ~2.0–2.7 s | yes |
| "What is customer due diligence?" | — (answered) | ~4.5–5.3 s, first words after ~0.6 s | yes |

**2. No single threshold separates "answerable" from "almost answerable".** Across seven test queries, the
best answerable question scored 0.157 and the worst 0.202 (Chroma distance; lower is closer). A question
about *US* (FinCEN) requirements — not covered by the corpus — scored 0.206. The two groups overlap,
because an embedding averages the meaning of the whole sentence and "FinCEN" or "US" is one or two tokens
among many AML terms. So the threshold (0.24) is set to reliably stop clearly off-topic questions, with
margin on both sides, and near-misses are left to the grounded prompt (5/5 refusals in repeated runs).
This is a structural limit of dense retrieval, documented rather than hidden.

**3. Cold starts depend on the deploy, not just the code.** The first request after deploying a new image
took ~30 s (Lambda converting the image); later cold starts took 3.7–5 s. Streaming means users see the
first words in under a second once the function is warm.

## Key design decisions

Full reasoning, alternatives and evidence are in [`docs/ARCHITECTURE_DECISIONS.md`](docs/ARCHITECTURE_DECISIONS.md).

| Decision | Choice | Why |
|---|---|---|
| Anti-hallucination | Pre-LLM score gate + grounded prompt | Deterministic and auditable where possible; prompt covers the gate's blind spot (ADR-003, 011) |
| Compute | FastAPI + SSE on Lambda, not Streamlit on Fargate | Streamlit needs persistent WebSockets (always-on billing); request/response scales to zero (ADR-015) |
| Streaming on Lambda | Lambda Web Adapter, `RESPONSE_STREAM` | Mangum buffers whole responses; LWA proxies real HTTP and streams (ADR-017) |
| Vector store | ChromaDB baked into the container image | Read-only, 11 MB, versioned with the code; no external dependency (ADR-016) |
| Embeddings | `gemini-embedding-001` at 768 dimensions | Cost and latency; no measurable precision loss at this corpus size (ADR-007) |
| Ingestion | Deterministic per-page chunk IDs + skip-existing resume | Free-tier quota counts texts, not requests, so re-runs must be idempotent (ADR-008) |
| Secrets | API key in SSM Parameter Store, least-privilege IAM | Secret never appears in function config (ADR-018) |
| Frontend hosting | Private S3 bucket + CloudFront with Origin Access Control | HTTPS without making the bucket public; free flat-rate plan caps cost (ADR-021) |
| Access | Shared demo token checked server-side, fail closed | Protects API quota on a public endpoint; frontend-only checks are bypassable (ADR-022) |

## Corpus

| Document | Pages |
|---|---|
| HKMA Supervisory Policy Manual AML-1 — Supervisory Approach on AML/CFT | 23 |
| HKMA Guideline on AML/CFT (for Authorized Institutions) | 91 |
| SFC Guideline on AML/CFT (for LCs and SFC-licensed VASPs), June 2023 | 211 |

325 pages → 873 chunks (1,000 characters, 200 overlap). The 2021 SFC guideline was deliberately excluded:
indexing two versions of the same rules lets the model cite superseded provisions.

The PDFs are public documents from [hkma.gov.hk](https://www.hkma.gov.hk) and [sfc.hk](https://www.sfc.hk)
and are not included in this repository. The prebuilt vector store (`.chroma/`) is.

## Project structure

```
main.py                  FastAPI app: /health, /verify, POST /query (SSE)
app/api/rag_chain.py     retrieval, score gate, grounded prompt, citations
app/config.py            API key from env/.env locally, SSM on Lambda
ingestion/ingest.py      PDF → chunks → embeddings → ChromaDB (offline, one-off)
.chroma/                 prebuilt vector store (873 chunks)
frontend/                static page: vanilla JS, SSE parsing over fetch
scripts/                 diagnostic scripts (not tests)
tests/                   pytest and node tests; run in GitHub Actions on every pull request
evidence/                raw outputs behind the measurements above
docs/                    architecture decision log
```

Runtime and ingestion have separate dependency files: the Lambda image never sees a PDF, so loaders and
text splitters are left out (image 521 MB → 305 MB).

## Running locally

Requires Python 3.12 and a Google AI Studio API key.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export GOOGLE_API_KEY=...     # or put it in .env
export DEMO_TOKEN=dev-token   # without it, protected endpoints return 503 (fail closed)
uvicorn main:app --port 8000

curl -N -H "X-Demo-Token: dev-token" -H "Content-Type: application/json" \
  -d '{"question": "What is customer due diligence?"}' http://127.0.0.1:8000/query
```

The prebuilt `.chroma/` is used as-is. To rebuild it, place the PDFs in `data/` and run
`pip install -r requirements-ingest.txt && python ingestion/ingest.py`. Changing the chunking parameters or
embedding model requires deleting `.chroma/` and re-ingesting.

`requirements.txt` and `requirements-ingest.txt` are generated from the matching `.in` files; do not edit them
by hand. ADR-024 has the upgrade commands.

The frontend (`frontend/`) points at the deployed API. Serve it locally with
`python3 -m http.server 3000` from that folder (the API's CORS allows `http://localhost:3000`), or change
`API_URL` in `frontend/app.js` to use a local server.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
node --test tests/frontend/app.test.cjs   # Node 22, no packages needed
```

No API key is needed: the model is faked and network access is blocked.

## Deployment

Container image (arm64) on Amazon ECR → AWS Lambda with a Function URL in `RESPONSE_STREAM` mode.
Built with:

```bash
docker buildx build --platform linux/arm64 --provenance=false --sbom=false \
  --output type=image,oci-mediatypes=false -t <account>.dkr.ecr.<region>.amazonaws.com/regtech-rag:latest --push .
```

The extra flags matter: by default buildx pushes a multi-manifest index that Lambda rejects. Lambda's
filesystem is read-only, so the baked-in vector store is copied to `/tmp` at startup (ChromaDB needs a
writable SQLite connection even for reads).

The frontend is synced to a private S3 bucket and served through CloudFront using Origin Access Control:

```bash
aws s3 sync frontend/ s3://<bucket>/ --delete
aws cloudfront create-invalidation --distribution-id <id> --paths "/*"
```

## Known limitations

- **Realistic phrasing is often refused.** A question with an added instruction ("…, answer in traditional
  Chinese") was refused although the plain question is answered. The threshold was set using questions
  phrased in the documents' own English terms, so the false-refusal rate on real-world questions has not
  been measured yet — this is the next piece of work.
- **Near-miss questions pass the gate** (finding 2). They are caught by the prompt, which is probabilistic;
  stability was verified on one query, not in general.
- **Model self-refusal is detected by string comparison**, which can break if the model rewords its
  refusal or answers in another language. Tool-calling is the planned replacement.
- **Audit logging is partial:** only gate refusals are logged.
- **Single embedding provider:** the vector store is tied to `gemini-embedding-001`; if that model is
  retired, the store must be rebuilt and the threshold re-measured.
- **No evaluation suite yet.** The automated tests cover the gate, API and frontend with a faked model; they
  say nothing about answer quality. Quality measurements so far are scripted experiments.
- Infrastructure was created in the AWS console; there is no infrastructure-as-code yet.

## Roadmap

- Structured audit log (one JSON line per request, without raw query text until PII masking exists)
- Evaluation suite with known-good / near-miss / known-bad cases and realistic variants (added instructions,
  colloquial and Chinese phrasing)
- Hybrid retrieval (BM25 + dense) to catch near-misses such as out-of-jurisdiction questions
- PII masking (HKID, names) before queries reach the LLM
- Amazon Bedrock as the production LLM (IAM-signed, no API key) and Terraform for the stack

## How this was built

The core RAG logic — ingestion, retrieval, the score gate and citations — was written by me, with AI
assistants used as tutors and reviewers. The frontend and infrastructure boilerplate were AI-assisted.
Since November 2026, hardening changes and tests have been drafted by AI agents under the rules in
[AGENTS.md](AGENTS.md); I review, merge and deploy them.
Every architectural decision, including the ones that turned out wrong and were corrected, is recorded in
the [decision log](docs/ARCHITECTURE_DECISIONS.md).

## Tech stack

Python 3.12 · LangChain · ChromaDB · Gemini 2.5 Flash · gemini-embedding-001 · FastAPI · Server-Sent
Events · AWS Lambda · Lambda Web Adapter · Amazon ECR · SSM Parameter Store · Amazon S3 · Amazon
CloudFront · vanilla JavaScript · Pico.css
