# Architecture Decision Log — RegTech Compliance RAG

> Each architectural decision, why it was made, and the evidence behind it.
> Format: Context / Choice / Rationale / Trade-offs / Status.
> Guiding rule: **code is a claim, and so is every decision.**
>
> **Discipline: this log never runs ahead of the code.** Only decisions that are actually implemented
> are marked Accepted; anything else is marked `Pending` or `Deferred`.

**Progress:** Layer 0 ✅ | Layer 1 ✅ (873 chunks) | Layer 2 ✅ | Layer 3 ✅ | Layer 4 main line ✅ (live on AWS) |
Frontend ✅ (live on CloudFront) | Access control ✅ (live) | Evaluation ⬅️

---

## ADR-001 — Why RAG instead of a general-purpose LLM

- **Choice:** Retrieval-Augmented Generation. The LLM may only answer from retrieved source documents.
- **Rationale:** A general-purpose LLM has two fatal problems for compliance work: outdated training data,
  and hallucination with no traceable source. In a compliance context, the answer and its source are one
  unit; neither is useful without the other (auditability).
- **Status:** ✅ Accepted

---

## ADR-002 — New repository rather than forking an earlier RAG prototype

- **Choice:** Start from a clean repository. An earlier prototype (ATO tax assistant) is kept only as a
  reference.
- **Rationale:** The earlier prototype's anti-hallucination was **prompt-only**: it computed similarity
  scores but never used them to gate anything. Code I do not fully understand is a liability, not an asset.
- **Status:** ✅ Accepted

---

## ADR-003 — Anti-hallucination: defence in depth ⭐⭐

- **Choice:** Two complementary layers, not one or the other:
  1. **Score gate (deterministic):** if the top retrieval score is above the threshold, **the LLM is never
     called** and the system refuses.
  2. **Grounded prompt (probabilistic):** the LLM is instructed to answer only from the supplied context.
- **Production evidence (2026-09-06, Lambda logs):**
  | Query | Stopped by | Duration | LLM called? |
  |---|---|---|---|
  | "What should I eat tonight" (known-bad, 0.3107) | score gate | **172 ms** | ❌ no |
  | "FinCEN's CDD requirements for US banks" (near-miss, ~0.206) | grounded prompt | **2663 ms** | ✅ yes |
  | "What is customer due diligence" (known-good) | not stopped, answered | 4532 ms | ✅ yes |
  - **15× faster with zero LLM cost.** The gate's value is not only that it refuses, but that it knows to
    refuse without calling the model.
  - The log line `REFUSED | reason=score_gate | top_score=0.3107` provides an **audit trail**.
- **Rationale:**
  - A grounded prompt is probabilistic: the model has to choose to comply every time, with no enforcement.
  - The score gate is deterministic code: reproducible, no LLM call, and **auditable**. If a regulator asks
    "how do you prove it won't make things up?", "score 0.271 exceeded threshold 0.24" is a far stronger
    answer than "we told the model not to".
  - **Neither layer is complete on its own.** The gate cannot stop near-miss queries (their scores overlap
    with valid ones, see ADR-011); the grounded prompt covers that gap.
- **Common misconceptions:**
  - ❌ "The score gate means the LLM can never hallucinate." Too strong; it only removes clearly off-topic
    queries.
  - ❌ Using a second LLM or classifier to judge the first LLM's answer. Rejected, see ADR-014.
- **Summary:**
  > The grounded prompt is probabilistic and unenforced. The score gate is deterministic: above the
  > threshold, the LLM is never called — zero cost, reproducible, auditable. Neither is complete: the gate
  > misses near-miss queries, and the prompt covers that gap. This is defence in depth, not a choice
  > between the two.
- **Status:** ✅ Both layers implemented and verified in production

---

## ADR-004 — Corpus selection

- **Choice:** Three text-based PDFs (325 pages): HKMA SPM AML-1 (23 pp), HKMA AML/CFT Guideline for AIs
  (AML-2, 91 pp), and the SFC AML/CFT Guideline for LCs and SFC-licensed VASPs, June 2023 (211 pp).
  **The 2021 SFC version was removed.**
- **Rationale:** Old and new versions of the same guideline are conflicting content; with both indexed,
  the LLM may cite a superseded provision. The two HKMA documents are complementary (supervisory approach
  vs. practical requirements), not competing versions.
- **Clarification (common misconception):** duplicate content **does not distort pairwise similarity
  scores** — each score is computed independently between the query and one chunk. The real danger is that
  conflicting versions **both make it into the top-k** and reach the context window together.
- **Status:** ✅ Accepted

---

## ADR-005 — Corpus validation

- **Choice:** Extract text from the first few pages with `pypdf.PdfReader`; more than 200 characters means a
  text-based PDF.
- **Rationale:** **A document that NotebookLM can read is not necessarily one the RAG pipeline can ingest.**
  NotebookLM runs OCR internally; `PyPDFLoader` does not. Validation must use the same library as ingestion.
- **Pitfalls encountered:** one download was scanned JPEGs zipped and renamed to `.pdf`; another was
  corrupted (header was not `%PDF`). Lesson: always run `file` and check magic bytes.
- **Status:** ✅ Accepted

---

## ADR-006 — Loading and chunking

- **Choice:** `PyPDFDirectoryLoader` + `RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)`
  + `split_documents()`
- **Measured:** 325 pages → **873 chunks**; min 109 / max 999 / **avg 824** characters.
- **Chunking trade-off (stated precisely):**
  - Too large: each chunk is represented by **a single fixed-size vector**; the more topics it mixes, the
    more it becomes a blurred average → **retrieval precision drops**.
  - Not "too large is hard for the embedding model" — the problem is semantic dilution, not compute.
  - Too small: complete requirements get split mid-sentence, and the chunk count (and cost) grows.
- **Page metadata:** `split_documents()` makes every child chunk **inherit** its parent page's metadata ✅
  - **`page` is 0-indexed; `page_label` is the page number printed on the PDF. Citations must use
    `page_label`.**
- **`source` normalisation:** not done at ingest; `os.path.basename()` is applied at render time.
  Why: the chunk ID includes `source` (ADR-008), so changing `source` would change every ID and leave
  **orphan records** in the store.
- **Status:** ✅ Accepted

---

## ADR-007 — Embedding model and dimensions

- **Choice:** `gemini-embedding-001` with **`output_dimensionality=768`** (instead of the default 3072).
- **Rationale:** 873 × 3072 × 4 bytes ≈ 10.7 MB; 768 dimensions needs a quarter of that, and managed vector
  stores bill by storage. For a corpus this small, the precision difference is negligible; the bottleneck is
  chunking and the threshold, not dimensionality.
- **Not a valid reason:** ❌ "the curse of dimensionality hurts precision at 3072". That effect is significant
  for random or uniformly distributed data; embedding vectors lie on a much lower-dimensional manifold, and
  high-dimensional embeddings typically do not lose precision (OpenAI's `text-embedding-3-large` uses 3072
  dimensions and scores highest in its family). **The real reason is cost and latency, not precision.**
- **Store and query must use the same model:** an embedding model is a deterministic function; different
  models produce different vector spaces, and different dimensions make comparison impossible.
- **Known risk — vendor lock-in:**
  - The vector store is bound to `gemini-embedding-001`. The coupling itself is structural and unavoidable.
  - The risk that the model **disappears** comes from choosing a proprietary API; `text-embedding-004` was
    shut down on 2026-01-14.
  - **Mitigations:** ① `.chroma/` is committed to the repo, so the artifact survives the model
    ② all parameters are recorded here (chunk 1000/200, 768 d, model name) ③ production would move to
    Bedrock, which has an enterprise model lifecycle.
  - **Complete fix:** an open-weight model (BGE, E5) whose weights never disappear. **Rejected for now:**
    image size would grow from ~316 MB to 2.5 GB+, with unacceptable cold starts.
- **Status:** ✅ Accepted

---

## ADR-008 — Rate limiting, batching and idempotent ingestion ⭐

- **Finding 1: the free tier has two independent quotas**
  | | Per minute | Per day |
  |---|---|---|
  | Limit | 100 | **1000** |
  | Affected by `sleep_sec` | ✅ | ❌ not at all |
  | Affected by `batch_size` | indirectly | ❌ no (see finding 2) |
  | Does retry help? | ✅ | ❌ only after the daily reset |
  - The `quotaId` in a 429 response says which quota was hit. **Read it every time.**
  - When the daily quota is exhausted the error still says `Please retry in 26s` — **misleading**.
- **Finding 2 (verified by experiment): the daily quota counts texts, not requests**
  - One `embed_documents()` call with 50 texts (isolated from Chroma) → usage **+50**.
  - `batch_size` cannot save daily quota, so **idempotent ingestion is required infrastructure**, not a
    workaround.
- **`InMemoryRateLimiter` not used:** that parameter is designed for `BaseChatModel`; passed to other
  classes it **silently does nothing**. The worst outcome is believing pacing is active when it isn't.
- **Choice (idempotency):** deterministic chunk ID = **per-page index** `f"{source}:{page}:{idx_within_page}"`
  - Chroma's default random UUIDs mean every re-run inserts duplicates (observed: ~1,100 records for 873
    chunks).
  - Global index ❌ ties IDs to file order; per-file index ✅ workable; **per-page index ✅ chosen** (finer
    granularity).
- **Operational rule:**
  > **Changing `chunk_size`, `chunk_overlap`, the embedding model or its dimensions requires wiping and
  > re-ingesting the whole vector store.** The vector store is a function of
  > **(corpus × chunking parameters × embedding model)** — not a database but a **derived artifact**.
- **Choice (resume):** **skip actively** — `existing = set(vs.get()["ids"])`, and skip any batch whose IDs
  all exist, without calling the API. Better than passive upsert (which embeds first and still spends
  quota) and better than a checkpoint file (which can drift from the store's real state).
- **Verify, don't infer:** the log said 810 chunks; `_collection.count()` showed 1,100.
- **Status:** ✅ Done — 873 chunks, count verified = 873

---

## ADR-009 — Similarity score direction

- **Finding:** **Chroma returns a distance: lower = more relevant.**
- **Gate logic: `if top_score > threshold: refuse`**
  - **Very easy to state backwards; it happened twice:** ① described verbally as "below threshold →
    refuse" ② the first `REFUSAL_MESSAGE` read "The score is below the design threshold" — the code was
    right (`>`) but the user-facing text was inverted.
- **Status:** ✅ Confirmed

---

## ADR-010 — Retrieval k

- **Choice:** **k = 5**
- **Measured k sweep:** rank 1 = 0.1918 / rank 4 = 0.1978 / rank 10 = 0.2044 / rank 20 = 0.2129
- **Finding: this corpus has no "score cliff".** From rank 1 to rank 20 the score rises only 0.021.
  **Cause: the corpus is highly homogeneous** (all three documents are AML/CFT guidance with shared
  vocabulary, and CDD runs through several chapters), so the embedding space is dense. **k is therefore not
  set by where a cliff appears**, but by how much context answers the question without adding noise.
- **Quota clarification:** a larger k costs **no** extra quota — the query is embedded once; the
  nearest-neighbour search is local.
- **Limitation:** the sweep used a single query; topics with different density may behave differently.
  Not yet re-tested.
- **Status:** ✅ Accepted

---

## ADR-011 — Score threshold ⭐⭐⭐

- **Full measurements (7 queries):**
  | Type | Query | Top score |
  |---|---|---|
  | known-good | When can simplified due diligence be applied? | **0.1566** |
  | known-good | What CDD records must be retained? | **0.1652** |
  | known-good | What is customer due diligence? | **0.1918** |
  | known-good | Do I need to verify a customer's residential address? | **0.1974** |
  | known-good | What happens if a customer refuses to provide identification? | **0.2020** |
  | near-miss | What are FinCEN's CDD requirements for US banks? | **0.2061** |
  | known-bad | 今晚食咩好? ("What should I eat tonight?", Cantonese) | **0.2710** |
- **Threshold sweep (0.20 → 0.25):**
  | Threshold | Result |
  |---|---|
  | 0.20 | Stops the near-miss, but **wrongly refuses the 0.2020 known-good query** |
  | 0.21–0.25 | All known-good pass, near-miss passes, known-bad refused |
- **Core finding: the known-good and near-miss distributions actually overlap, so no single threshold
  can separate them.**
  ```
  known-good:  0.157 ──────────────── 0.202
  near-miss:                    0.202 ── 0.207     ← only 0.004 apart
                    ~0.06 gap
  known-bad:   0.271
  ```
- **Why near-misses can't be separated (mechanism):** an embedding is a semantic average of the whole
  sentence. In "What are **FinCEN's** CDD requirements for **US** banks?", `CDD`, `requirements` and
  `banks` carry most of the meaning; `FinCEN` and `US` are one or two tokens. **The embedding has no
  notion of a decisive qualifier**, so the vector still lands in the middle of the AML/CDD region.
  This is a **structural limit of dense retrieval**, not a bug or a tuning problem.
- **Choice:** **`SCORE_THRESHOLD = 0.24`**
- **Rationale:** **the threshold's role is redefined.** It is *not* meant to separate near-misses (it
  can't); it deterministically stops **known-bad** queries. Near-misses are handled by the grounded prompt
  (verified 5/5). 0.24 leaves a **0.038 margin** above the highest known-good (0.2020) and **0.031** below
  known-bad (0.2710), so small phrasing changes will not flip a result.
- **Trade-off:** tighter → more false refusals; looser → the gate does nothing. **For compliance, letting a
  near-miss through to the prompt layer is preferable to refusing a valid question.**
- **Production observation (2026-09-06):** the English known-bad query "What should I eat tonight" scored
  **0.3107**, higher than the Cantonese version (0.2710). Distributions may differ by language; not yet
  tested systematically. The conclusion is unchanged (both are well above 0.24).
- **Test-design lesson:** the first "near-miss" designed was "GDPR data retention period" — which was
  **actually known-good**, because the corpus contains the HK AMLO five-year record-keeping requirement.
  **When designing a negative test case, verify that the corpus really lacks the answer.**
- **Observation:** queries phrased in the corpus's own terminology score lower (better)
  ("simplified due diligence" = 0.1566 vs. colloquial "residential address" = 0.1974). The UI could offer
  example queries.
- **Status:** ✅ Accepted (0.24)

---

## ADR-012 — Grounded prompt

- **Choice:** XML-style tags separate instructions from data (`<rules>` / `<context>`).
- **Rationale:** tags help the model distinguish instructions from data and reduce **prompt injection**
  risk. **Direct instructions beat polite ones** — models lean towards helpfulness and treat "a little
  background knowledge" as helping.
- **Finding: the LLM copies the `[Source: ..., Page ...]` markers from the context into its answer**
  - With no rule against it, the first version cited "...(AML-2.pdf, Page 19)" inline.
  - **This conflicts with ADR-003:** citations must be rendered deterministically from metadata; a model's
    own citations can be omitted, invented or wrong, and **two citation sets can disagree**.
  - **Fix:** an explicit rule forbidding it → no further inline citations observed ✅
  - Alternative considered: removing the markers from the context. Rejected because the markers make the
    context debuggable.
- **Stability test:** the near-miss query was run **5 times; 5/5 refused** with identical wording.
  - **Sample limitation: one query only.** Other variants, phrasings and larger k are untested. **This does
    not show the prompt is generally robust.**
- **Unified refusal wording:** the prompt layer and the gate use **the same** user-facing message;
  diagnostic detail goes to `refusal_reason` and the logs. Unified wording gives a consistent user
  experience; separate logs support ① debugging ② the **audit trail** ③ measuring the false-refusal rate.
- **Status:** ✅ Accepted

---

## ADR-013 — LCEL chain

- **Choice:** `chain = prompt | llm`
- **Mechanism:** `|` is the LangChain Expression Language pipe (like a Unix pipe or a Spring filter chain).
  `ChatPromptTemplate` fills the placeholders → messages → LLM → returns an **`AIMessage`** (use `.content`).
- **Pitfall:** the first prompt version had **no `{context}` placeholder**. The retrieved context was
  **silently ignored** — the model never saw it, and **no error was raised**.
  - **Debugging tip:** `prompt.invoke({...})` only fills the template; it does not call the LLM or use quota.
- **Status:** ✅ Accepted

---

## ADR-014 — Score gate implementation, RAGResponse, refusal detection ⭐

- **Gate position (critical):** `retrieve → should_refuse? → (only if it passes) format → LLM → citations`
  - **The gate must run before the LLM call.** It was once misunderstood as "judge the response
    afterwards" — which ① saves no cost or latency and ② needs a heuristic to judge the response, **falling
    back into prompt-only territory**.
- **`should_refuse` looks only at the top-1 score**
  - "Top-1 plus at least N chunks under the threshold" was considered and **rejected**.
  - **Data:** with no score cliff, top-1 and top-5 differ by ~0.008, so the count of passing chunks is
    effectively always 0 or 5 and the second condition never changes the outcome.
  - A condition that never fires only looks robust and has no defensible value for N.
- **`RAGResponse` is a `dataclass`** (closest to Java's Lombok `@Data`; standard library).
  - Not pydantic: all data is produced internally, so runtime validation adds nothing yet.
  - **Python pitfall:** mutable defaults need `field(default_factory=list)`; `= []` is shared by all
    instances.
- **`render_citations`:** `f"{basename(source)} p.{page_label}"`, de-duplicated with `dict.fromkeys()` to
  **preserve relevance order** (`set()` would reorder).
- **No citations on refusal:** a gate refusal means none of these sources was relevant enough; showing them
  would **mislead**.
- **LLM self-refusal detection — known to be fragile**
  - **Implementation:** full-buffer string comparison (`.strip().lower().rstrip(".")`).
  - **Known weaknesses:** ① model drift (a new model may reword it) ② temperature randomness
    ③ language (a user asking in Chinese may get a Chinese refusal).
  - **Why not a prefix check:** SSE chunks do not align with word boundaries. **In production, the
    near-miss refusal message arrived split across two chunks**; the full-buffer check still worked, a
    prefix check would have failed. Buffering costs a few hundred bytes.
  - **Alternatives considered:**
    - ✅ **Tool calling (the right upgrade path → future work):** require the model to call a
      `refuse_to_answer` tool, turning probabilistic text into a structured signal. In LangChain this is
      `llm.bind_tools()` + `response.tool_calls`, **not** the OpenAI SDK syntax found in most online
      examples.
    - ❌ **Guardrail model (a second LLM or classifier judges the answer) — rejected.** It still uses a
      probabilistic model to judge probabilistic output, adds no determinism, and is **not auditable**.
      It conflicts with ADR-003.
  - **Why tool calling isn't done yet:** this is a **UI accuracy** issue, not a **hallucination risk**; the
    core guarantee is unaffected. Timeboxed.
- **Status:** ✅ Implemented (string-comparison version)

---

# Layer 4 — AWS deployment

## ADR-015 — Deployment shape: FastAPI + SSE on Lambda (not Streamlit on Fargate) ⭐⭐

- **Context:** the RAG chain was a Python module with no entry point. How do users reach it?
- **Candidates:** ① Streamlit web app ② REST API only ③ **API + frontend**
- **Choice:** **FastAPI with Server-Sent Events, packaged as a Lambda container image and exposed through
  a Lambda Function URL.**
- **Reasoning chain (the core of this layer):**
  ```
  Streamlit needs WebSockets + a long-running process
        ↓
  cannot run on request-scoped compute (Lambda)
        ↓
  needs an always-on container or VM
        ↓
  = billed 24×7 (Fargate ~US$7–15/month) + HTTPS needs a load balancer (ALB from ~US$16/month)
  ```
  versus:
  ```
  FastAPI + SSE = request/response, stateless
        ↓
  runs on Lambda (scales to zero; no requests, no charge)
        ↓
  Function URL provides HTTPS; no ALB, no public IPv4 charge
        ↓
  ≈ US$0 when idle (Lambda Always Free: 1M requests + 400K GB-seconds per month)
  ```
- **This overturned three assumptions in the initial plan:**
  1. "Streamlit on App Runner/Fargate" → **App Runner cannot run Streamlit**: its managed load balancer
     does not support WebSockets (roadmap issue #13, closed as "not planned").
  2. "Pinecone or OpenSearch Serverless for production" → **OpenSearch Serverless's minimum dev config is
     ≈ US$174/month (production ≈ US$350/month)**, 10–20× the project budget.
  3. "Lambda container image to solve zip size / cold start" → for Streamlit, Lambda is an **architectural
     mismatch**, not a packaging problem.
- **Two common misconceptions corrected:**
  - ❌ "Streamlit uses WebSockets, so it streams better." The WebSocket is Streamlit's transport for its
    rerun model, not a streaming feature. **FastAPI + SSE streams just as well.** SSE is the protocol the
    OpenAI and Anthropic streaming APIs use (one-way server → client, plain HTTP, automatic reconnect,
    proxy- and CDN-friendly).
  - ❌ "Fargate can scale to zero and wake on demand." **ECS Fargate has no native scale-to-zero with
    wake-up.** Something always-on would have to receive the first request, the user waits 1–2 minutes, and
    a new task gets a new public IP that DNS must follow. **Impractical for a demo.** (App Runner can scale
    to zero but lacks WebSockets — not a coincidence: **scale-to-zero and persistent connections are
    fundamentally at odds**.)
- **Trade-offs:** a frontend must be written in HTML/JS (versus a few dozen lines of Streamlit), and there
  are cold starts. The frontend cost is small given my JavaScript background, and the UI is fully under my
  control.
- **Summary:**
  > I didn't rewrite the app to fit a platform; I chose compute that fits the workload. Streamlit needs
  > persistent connections, which conflict with scale-to-zero. This is a near-zero-traffic demo, so
  > request/response with SSE makes the idle cost genuinely zero.
- **Status:** ✅ Accepted and live

---

## ADR-016 — Vector store deployment: baked into the container image (Option A)

- **Context:** how does `.chroma/` (11 MB) reach Lambda?
- **Choice:** **copy it into the container image** (`COPY .chroma/ /app/.chroma/`).
- **Options considered:**
  | Option | Decision |
  |---|---|
  | **A. Bake into image** | ✅ chosen |
  | B. Store in S3, download to `/tmp` on cold start | ❌ |
  | C. Managed vector DB (Pinecone) | ❌ |
- **Rationale:**
  - **Immutable:** the image contains the code and its matching vector store, **versioned together**, so
    "new chunking code with an old vector store" cannot happen.
  - Consistent with ADR-008: a derived artifact should be versioned and deployed with the code that
    derives it.
  - **No runtime external dependency**; data stays inside the AWS boundary.
  - **A container image was already required** (runtime dependencies are 305 MB, above Lambda's 250 MB zip
    limit), so adding 11 MB is one `COPY` line.
- **Why not C:** Pinecone's Starter tier **pauses an index after ~3 weeks of inactivity** — fatal for a
  portfolio demo opened a month later — and adds a third-party data-residency question.
- **Why not B:** `/tmp` is not guaranteed across invocations; it needs defensive code plus S3 IAM, and
  **B needs the `/tmp` copy below anyway**, plus download logic.
- **Trade-off:** re-ingestion means rebuilding and redeploying the image. **Acceptable because regulatory
  guidelines change roughly yearly.** That premise is what makes the trade-off valid; frequently changing
  data would not suit Option A.
- **Correction from testing:**
  > **ChromaDB needs a writable SQLite connection even for read-only queries** (WAL / journal / locks), and
  > Lambda's filesystem is **read-only except `/tmp`**. Actual error:
  > `chromadb.errors.InternalError: (code: 8) attempt to write a readonly database`
  >
  > **Fix:** at startup, copy the baked-in `.chroma/` to `/tmp/chroma` and open it there (11 MB, ~100 ms,
  > once per cold start, skipped if already present).
  >
  > This weakens the original "zero extra complexity" argument, but **Option B needs the same step**, so the
  > conclusion stands.
- **Status:** ✅ Accepted and implemented

---

## ADR-017 — Container image: Lambda Web Adapter, arm64, buildx ⭐

- **Choice:** `python:3.12-slim` + **AWS Lambda Web Adapter (LWA)**, arm64, Function URL in
  `RESPONSE_STREAM` invoke mode.
- **LWA vs. Mangum (key decision):**
  | | Mangum | **LWA** |
  |---|---|---|
  | Form | Python library | Lambda **extension** |
  | Mechanism | Translates the event to ASGI and **collects the full response** | A real HTTP proxy to the app |
  | Streaming | ❌ **not possible** (buffers by design) | ✅ **yes** |
  | Does the app know it's on Lambda? | Yes (`handler = Mangum(app)`) | **No** |
  - Bonus: **the same image runs unchanged on Fargate/ECS** — the app is a plain uvicorn server.
- **Go/no-go spike (2026-08-23):** a minimal FastAPI app with one SSE endpoint emitting a word per second
  verified that Lambda really streams, **without touching the RAG code**. Words appearing one by one with
  `curl -N` = pass.
- **Three pitfalls hit in practice:**
  1. **buildx produces a manifest list by default, which Lambda rejects** —
     `The image manifest, config or layer media type for the source image ... is not supported`.
     **Fix:** `--provenance=false --sbom=false --output type=image,oci-mediatypes=false`.
     **Verify:** `describe-images` should report `imageManifestMediaType` =
     `application/vnd.docker.distribution.manifest.v2+json`, **not** `...manifest.list.v2+json`.
     The AWS console's suggested fix ("add a CMD that specifies the Lambda handler") is **wrong for an LWA
     architecture** and would break the Dockerfile.
  2. **`AWS_LWA_PORT` must match the uvicorn port** — LWA defaults to **8080**. Symptom:
     `app is not ready after 2000ms url=http://127.0.0.1:8080/` while
     `Uvicorn running on http://0.0.0.0:8000`.
  3. **Architecture must match in three places:** `docker build --platform`, the ECR image and the Lambda
     setting. Any mismatch fails with unclear errors.
- **arm64:** native builds on Apple Silicon (much faster rebuilds); Lambda arm64 is ~20% cheaper.
  `chromadb` (C extensions), `langchain-chroma` and `langchain-google-genai` all have arm64 wheels ✅
- **Image size optimisation (measured):**
  | Version | Size |
  |---|---|
  | Initial (all dependencies) | **521 MB** |
  | Without Streamlit and ingestion-only dependencies | **305 MB** (−41%) |
  | + `.chroma/` (11 MB) | ~316 MB |
  - **Why ingestion dependencies stay out:** ingestion and serving are **separate stages**, and `.chroma/`
    is the only hand-off. Lambda **never sees a PDF**, so `pypdf`, the PDF loader and the text splitter are
    unused at runtime (like not shipping Maven inside a Spring Boot jar).
  - `streamlit` was the largest item (it pulls in pandas, pyarrow and altair).
- **Status:** ✅ Accepted and live

---

## ADR-018 — Secret management: SSM Parameter Store

- **Choice:** `GOOGLE_API_KEY` is stored in SSM Parameter Store as a **SecureString** and read by the Lambda
  execution role under a least-privilege policy. Locally, an env var or `.env` is used first; SSM is the
  fallback.
- **Rationale:**
  - Hands-on practice for the AWS SAA exam, and the same parameter can be reused by a future Fargate task.
  - The secret value does not appear in infrastructure config (a Lambda env var would appear in
    `get-function-configuration`, Terraform state and CloudFormation templates).
  - A standard parameter with the AWS-managed key is **free**.
  - **Honest caveat:** this project's threat model is one person and one free-tier key; the security
    argument should not be overstated. **The main value is hands-on practice.**
- **IAM policy (least privilege):**
  ```json
  {"Effect":"Allow","Action":"ssm:GetParameter",
   "Resource":"arn:aws:ssm:us-east-1:<ACCOUNT>:parameter/regtech/google-api-key"}
  ```
  - ARN format: the parameter name is `/regtech/...`, but the ARN has **no extra `/`** after `parameter`.
    Getting this wrong means AccessDenied.
  - **No `Resource: "*"`.**
- **Concept: the execution role is not your IAM user.** Local SSM tests run as the IAM user
  (AdministratorAccess); Lambda runs as its execution role (which by default can only write CloudWatch logs).
  **Working locally does not mean working on Lambda.**
- **Implementation:** `configure_api_key()` is **called explicitly** at module level (once per cold start),
  rather than relying on the side effect of `import config` — a linter flags such imports as unused and an
  IDE may delete them, after which Lambda starts without a key and the error points elsewhere.
- **This goes away with Bedrock:** Bedrock has **no API key**; the execution role signs requests with SigV4.
  So no rotation or caching was built.
- **Status:** ✅ Accepted and live

---

## ADR-019 — Streaming design: SSE events and refusals under streaming ⭐

- **Choice:** named SSE events — `event: token` (answer fragments), `event: done` (citations),
  `event: error`.
- **The core tension and its resolution:**
  ```
  Citations come from metadata and are ready as soon as retrieval finishes — independent of the LLM.
  But we don't know whether the LLM will refuse partway through.
        ↓
  Resolution: stream and buffer the full response at the same time;
              after the stream ends, compare it with the refusal message, then decide whether to send citations.
  ```
  - Citations are sent last **not because they're useless without the answer** (they're independent), but
    **because only the end of the stream reveals whether the model refused**.
- **Implementation notes:**
  - **`chunk.content` must be JSON-encoded.** SSE separates messages with `\n\n`, and LLM answers often
    contain line breaks; a raw `f"data: {content}"` **breaks the protocol**.
  - Empty chunks from `astream` are filtered out, to avoid triggering client render logic.
  - `astream` is wrapped in `try/except`; failures emit `event: error`. **Exception details are never sent
    to the client** (they could leak keys or paths) — logs get detail, the client gets a generic message.
  - Input limits: `Query(..., min_length=3, max_length=500)` against quota abuse. **`max_length` does not
    prevent prompt injection**; they are different threats.
- **Refusal latency (production):** gate refusal **172 ms** (no API call other than the query embedding);
  LLM self-refusal **2663 ms** (a full LLM round trip; streaming doesn't help for a short answer).
- **Status:** ✅ Accepted and live

---

## ADR-020 — Cold start observations (measured)

- **Measured `INIT_REPORT Init Duration`:**
  | Situation | Init | Notes |
  |---|---|---|
  | **First request after deploying a new image** | **9,999 ms → timeout, then ~20 s more** | Lambda pulls, unpacks and converts the image |
  | Later cold starts | **3.7–5.0 s** typical; up to 8.4 s seen soon after a deploy | Image blocks cached |
  | Warm invocation | 0 | — |
- **Key finding: the first request after `update-function-code` is especially slow** (one-time image
  conversion). **Warm the function with one request before a demo if it was just deployed.** This explains
  measuring 25 s and 3.8 s for the same code.
- **10-second init limit:** exceeding it triggers a **suppressed init** — the request isn't killed; Lambda
  abandons that init and redoes it in the invoke phase. Log symptom: `Phase: init Status: timeout` followed
  by `Phase: invoke`. **Total ≈ 10 s + actual init time.**
- **Memory:** 2048 MB configured; `Max Memory Used` 287–314 MB (~15%). **Memory is not the bottleneck, but
  memory determines CPU allocation**, and imports plus Chroma initialisation are CPU-bound. Not reduced on
  the basis of memory usage alone.
- **Latency breakdown (known-good query, warm):**
  ```
  0 ms      request
  197 ms    query embedding done
  645 ms    LLM starts
  4532 ms   done
  ```
  **The LLM is ~85% of the time and can't be optimised here — but with streaming, the first words appear
  after ~0.6 s.** That is the payoff of SSE.
- **Billed duration includes init** for container-image Lambdas: 8,375 ms = init 3,841 + duration 4,532.
- **Scale-to-zero observed:** after ~6.5 minutes idle, the log shows `Shutting down ... Finished server
  process`; the next request is a cold start.
- **Status:** ✅ Measured; not tuned

---

# Frontend and access control

## ADR-021 — Frontend: vanilla HTML/JS + Pico.css

- **Choice:** a single static page — `index.html`, `app.js`, `style.css` — with Pico.css from a CDN.
  No framework, no build step.
- **Rationale:**
  - One chat view with no routing and no shared state across components; a framework's value (components,
    state management) would go unused.
  - **The hardest part — SSE parsing — is identical with or without a framework.**
  - Static files can be synced to S3 directly, with no build pipeline.
  - All future work on the roadmap is backend work.
- **Considered:** Next.js (static export would drop SSR, API routes and image optimisation — the reasons to
  use it — so it would be framework cost without framework benefit); Vite + React (reasonable; revisit if
  chat history or multi-session features are added).
- **SSE client:** `fetch` + `ReadableStream`, because the native `EventSource` API **cannot send custom
  headers** (needed for ADR-022).
  - Network chunks do not align with SSE message boundaries, so incoming bytes are buffered and complete
    messages are cut at `\n\n` in a `while` loop (one chunk can hold several messages) — the same principle
    as the backend's full-buffer refusal check.
- **Hosting: private S3 bucket behind CloudFront with Origin Access Control (OAC).**
  - The bucket keeps **Block Public Access** on. The bucket policy allows only the
    `cloudfront.amazonaws.com` service principal to `s3:GetObject`, with an `AWS:SourceArn` condition
    naming this one distribution — without it, anyone could create their own distribution and read the
    bucket (confused deputy).
  - **Why not the S3 static website endpoint:** it serves HTTP only and requires a public bucket.
  - Default root object `index.html`; viewer protocol policy redirects HTTP to HTTPS; managed
    `CachingOptimized` cache policy.
  - **CloudFront Free flat-rate plan** rather than pay-as-you-go: no overage charges, so a traffic spike
    degrades delivery instead of producing a bill (fail closed on cost). The plan requires an attached AWS
    WAF web ACL. **That WAF protects only the static site** — the browser calls the Lambda Function URL
    directly, so the API's protection remains the demo token (ADR-022).
  - Updates: `aws s3 sync frontend/ s3://<bucket>/ --delete`, then a `/*` invalidation (otherwise edges keep
    serving the old `app.js` until the TTL expires). Versioned file names are the alternative at larger
    scale.
  - Without `s3:ListBucket`, S3 returns **403 for a missing object**,
    so a 403 can mean a wrong file name rather than a permissions problem.
- **Status:** ✅ Live on CloudFront.

---

## ADR-022 — Access control: shared demo token, verified server-side

- **Context:** the Function URL is public (`AUTH_TYPE=NONE`), and every query spends Gemini quota (1,000
  embeddings/day). Anyone who finds the URL can exhaust it.
- **Choice:** the frontend asks for a demo token and sends it as an `X-Demo-Token` header; FastAPI checks it
  in a dependency before any work is done.
  ```python
  def require_token(x_demo_token: str | None = Header(default=None)):
      if not DEMO_TOKEN:  raise HTTPException(503)            # fail closed: misconfigured = unavailable
      if not x_demo_token or not hmac.compare_digest(x_demo_token.encode(), DEMO_TOKEN.encode()):
          raise HTTPException(401)
  ```
  - `/query` and `/verify` depend on it; `/` and `/health` stay open for the Lambda Web Adapter readiness
    check.
  - The login screen calls `/verify` (no RAG work, no quota) and only stores the token after a 200.
- **Rationale and details:**
  - **Fail closed (consistent with ADR-003):** an earlier draft (`if DEMO_TOKEN and token != DEMO_TOKEN`)
    let **every** request through when the variable was unset. Now an unset token returns 503.
  - **503 vs. 401** distinguishes a configuration problem from a bad token.
  - **`Depends`** guarantees the check runs before `StreamingResponse` is returned, so the client receives a
    real 401.
  - **`hmac.compare_digest` on bytes:** constant-time comparison; comparing `str` raises `TypeError` on
    non-ASCII input, which would surface as a 500 instead of a 401.
  - **`Header(default=None)` is required:** without it, FastAPI reads the parameter from the **query
    string**, silently ignoring the header — every request would return 401.
- **Token storage: Lambda environment variable, not SSM.** The token is not a real secret — it is typed into
  the browser and visible in DevTools — so SSM's "keep it out of config" benefit does not apply. A changed
  token also needs no image rebuild. (`GOOGLE_API_KEY` stays in SSM because it is a real secret.)
- **Rejected:**
  - **Password check in the frontend only:** the Function URL is in the JavaScript, so anyone can call it
    directly and bypass the check. It protects nothing.
  - **Function URL `AWS_IAM` auth:** every request must be SigV4-signed with AWS credentials. A visitor has
    none, and putting credentials in the frontend would be worse than no auth.
- **What this is and isn't:** a gate against bots, crawlers and casual use of a leaked URL — not real
  authentication. It matches the actual threat (accidental quota exhaustion).
- **CORS is not a security control.** CORS is configured on the Function URL (allowed header
  `x-demo-token`), and the custom header triggers a preflight `OPTIONS` request. CORS only stops other
  websites' JavaScript from calling the API in a user's browser; `curl` is unaffected. CORS is configured in
  **one place only** (the Function URL, not also FastAPI middleware), since duplicate headers make browsers
  reject the response. Allowed origins are narrowed to the CloudFront domain plus `http://localhost:3000` for
  local development.
  - **Pitfall:** after deploying the frontend, login failed. A preflight `curl` with the CloudFront `Origin`
    returned no `Access-Control-Allow-Origin` header — the CORS update had not been applied. Verify CORS by
    sending a preflight for both an allowed and a disallowed origin; only the allowed one should get the
    header back. Browsers also cache preflight results (`MaxAge`), so retest in a fresh private window.
- **Audience split:** a token prompt would turn away a recruiter browsing a profile, so the live demo is for
  interviews (token shared privately) and a recorded walkthrough + README serve everyone else.
- **Status:** ✅ Live. Verified locally (200 / 401 / 401 / 200, and 503 with no token) and on Lambda through
  the CloudFront frontend.

---

## ADR-023 — Citation display

- **Choice:** the backend keeps returning raw citations (`"AML-2.pdf p.12"`); the frontend groups them by
  document and maps file names to readable titles:
  ```
  HKMA AML/CFT Guideline (AIs) — p.12, p.19
  SFC AML/CFT Guideline (2023) — p.32, p.31
  ```
- **Rationale:**
  - The backend stays the **source of truth** (deterministic, auditable); the frontend owns presentation.
    Hovering a title shows the original file name.
  - Groups and pages keep **relevance order** (first appearance), not numeric order — p.32 before p.31
    means p.32 was the stronger match.
  - Unknown files fall back to the raw file name (graceful degradation).
  - All server text is inserted with `textContent`, never `innerHTML`, to avoid XSS.
- **Trade-off:** adding a document means updating both ingestion and the frontend mapping. Acceptable for
  three documents; if the corpus grows, move display names into chunk metadata at ingest.
- **Known gap:** LLM answers contain Markdown (`*` bullets) shown as plain text. Rendering Markdown would
  need a parser **plus** a sanitiser (e.g. DOMPurify) — never raw HTML from an LLM.
- **Status:** ✅ Implemented (local)

---

## ADR-024 — Pinned dependencies

- **Context:** both requirements files listed bare package names, so every image build installed whatever
  was newest that day. `.chroma/` is a binary whose format depends on the `chromadb` version, and the
  Gemini library changes how a model is called. The deployed image matched no environment that had been
  measured: on 2026-11-15, the deploy date, PyPI's newest `langchain-google-genai` was 4.5.0, while the
  model comparison that day ran on 4.3.7.
- **Choice:** direct dependencies live in `requirements.in` and `requirements-ingest.in`.
  `uv pip compile` turns them into fully pinned `.txt` files, which the Dockerfile, CI and README
  commands install as before.
- **Which versions:**
  | Packages | Pinned to | Why |
  |---|---|---|
  | `langchain-google-genai`, `langchain-core` | 4.3.7, 1.6.1 | The last versions measured with real Gemini calls |
  | `chromadb` | 1.5.9 | Opens the committed store: 873 chunks, checked by `tests/test_store.py` |
  | everything else | newest compatible on 2026-12-27 | An August snapshot would bring back known, already fixed vulnerabilities (aiohttp, urllib3, certifi) |
- **Why not the newest Gemini library:** 4.6.1 recognises Gemini 4 models and sends them down different code
  paths; 4.3.7 does not. Upgrading may be an improvement, but it is a behaviour change and needs before
  and after measurements, so it is a separate step.
- **Runtime and ingestion must agree.** Ingestion writes the store that the runtime reads, so
  `requirements-ingest.in` is constrained by `requirements.txt`, and `tests/test_requirements.py` fails if
  a shared package differs.
- **To upgrade a package:** edit the `.in` file if it is pinned there, then run, in this order:
  ```bash
  uv pip compile requirements.in --universal --python-version 3.12 -o requirements.txt --upgrade-package <name>
  uv pip compile requirements-ingest.in --universal --python-version 3.12 -o requirements-ingest.txt
  ```
- **Trade-off:** security fixes no longer arrive by themselves; someone has to upgrade on purpose.
- **Checked against the real API (2026-12-27):** top scores match ADR-011 (0.1918 for the CDD question, 0.2061
  for FinCEN). With `gemini-3.5-flash-lite` as a stand-in, `POST /query` streamed two answers with citations and
  refused FinCEN.
- **Known gap:** no answer from `gemini-4-hydrogen`, the configured model, was obtained with this combination.
  It did not respond that day, even to a plain `curl` request without any of these libraries (one of six
  succeeded), so the cause is not the pinned versions. `google-genai` is 2.34.0; the version used in the
  November measurements was not recorded.
- **Status:** ✅ Implemented; not deployed yet

---

## Deferred / future work

**Deployment and operations**
- **Readiness check path** — set `AWS_LWA_READINESS_CHECK_PATH=/health` rather than relying on LWA
  accepting any status below 500 from `/`.
- **Serve the API through CloudFront as a second origin** — `/query` and `/verify` routed to the Function
  URL would put frontend and API on one origin and remove the need for CORS. Needs streaming and header
  forwarding verified through CloudFront.
- **Custom domain** — a subdomain on CloudFront needs an ACM certificate **in us-east-1**, an alternate domain
  name on the distribution, a DNS record, and the new origin added to the Function URL's CORS.
- **Kill switch / cost cap** — reserved concurrency (0 = emergency stop). Check `get-account-settings`
  first: AWS keeps at least 10 unreserved concurrency, so small accounts may not be able to reserve any.
- **Structured audit log** — one JSON line per request (retrieved sources, scores, refusal reason, latency,
  model and prompt version). **Do not log raw queries until PII masking exists**; set a log retention period
  (the default is never-expire).
- **IaC (Terraform)** — everything was created in the console. Gets harder the longer it waits (existing
  resources must be imported).
- **CI/CD (GitHub Actions)** — build, push, `update-function-code`.
- **Bedrock** — add `bedrock:InvokeModel` to the execution role and switch provider. SigV4 via the role
  means **no LLM API key exists anywhere**. To verify: Bedrock model availability in ap-east-1 (Hong Kong),
  which affects the data-residency argument.
- **`.chroma/` committed to git** — ✅ decided (makes CI builds possible; insurance against model
  deprecation). **Exit criterion:** git stores a new binary blob on every re-ingest and never deletes it;
  if history grows too large, move to Git LFS or an S3 artifact.

**Retrieval and grounding**
- **False refusals on real-world phrasing (found after deployment)** — "what is customer due diligence,
  answer in trad chinese" was refused, although the plain question is answered. Questions phrased in Chinese
  or carrying formatting instructions are untested; the seven ADR-011 queries all used the corpus's own
  English terminology, so the false-refusal rate on realistic questions is unknown. Next step: an evaluation
  set with a "variant" category (added instructions, colloquial phrasing, Chinese) to measure it, then fixes
  such as separating language preference from the question so only the question is embedded.
- **Tool-calling refusal signal** — removes the string-comparison fragility in ADR-014.
- **Hybrid retrieval (BM25 + dense)** — addresses the near-miss limit in ADR-011: `FinCEN` does not appear in
  the corpus, so its BM25 score would pull the combined score down.
- **Jev (TypeSafe AI, released 2026-09)** — a "System One" model that returns calibrated, typed decisions
  instead of text. A candidate for refusal detection and for "does this context answer the question?" on
  near-misses. **Not adopted:** early access only, a third-party API outside AWS (data residency), and still
  a probabilistic judgement (calibrated ≠ deterministic) — any threshold would need the same
  known-good/known-bad calibration as ADR-011.
- **Example queries in the UI** (see the ADR-011 observation).
- **Filter very short chunks** (min 109 characters — cover and contents pages).
- **Chunk-level de-duplication** (flag pairs with cosine > 0.95 for **manual** review).
- **PII masking** before the query reaches the LLM (HKID regex + name NER).
- **eval/ — citation faithfulness:** measure whether each sentence of an answer is supported by its cited
  chunks. A second-model judge is acceptable as an **offline evaluation metric**; as a **runtime gate** it
  would conflict with ADR-014.

**❌ Evaluated and rejected:** an LLM or classifier as a runtime guardrail for relevance or refusal (ADR-014).

---

## Tools vs. tests (naming discipline)

- `scripts/` — diagnostic and exploration scripts (no assertions; not tests).
- `tests/` — real pytest suites only.
- Presenting exploration scripts as tests is a red flag.
- **Conclusions belong in this log, not as comments pasted into scripts** (they go stale and mislead).
  **Scripts are evidence (reproducible); the ADR is the claim.**

---

## Engineering lessons

1. **The same typo bug twice:** `from_documents(chunks, ...)` should have been `batch`.
   → **Always smoke-test before a full run** (5 chunks, batch size 2, exercising both code paths).
2. **Verify, don't infer:** the log said 810; `count()` said 1,100.
3. **Isolate variables when diagnosing:** test quota accounting with `embed_documents()` directly, not
   through Chroma; spike Lambda streaming without the RAG code; test the container locally before AWS.
4. **Read error messages to the end:** "429" is not one error — `quotaId` distinguishes per-minute from
   daily; the Lambda log's `url=http://127.0.0.1:8080/` pointed straight at the port mismatch.
5. **Check online answers for currency and stack:** `text-embedding-004` was discontinued; tool-calling
   examples used OpenAI SDK syntax; the AWS console suggested adding a Lambda handler (wrong for LWA).
6. **Silent failures are the hardest:** a missing `{context}` placeholder, an `InMemoryRateLimiter` that
   did nothing, `logger.info` with no `basicConfig`, a FastAPI header parameter read from the query
   string — **none raised an error**. If you're not sure something took effect, verify it.
7. **Test cases need validating too:** the "near-miss" GDPR query turned out to be answerable from the
   corpus.
8. **Distance direction is easy to invert:** correct code, inverted user-facing message.
9. **Don't add parameters the data doesn't support:** a "at least N chunks under threshold" condition was
   nearly added; the data showed it would never fire.
10. **`localhost` and IPv4/IPv6:** local uvicorn bound IPv4 while a Docker container bound IPv6 `*:8000`;
    **both listened on the same port without a conflict**, and curl went to Docker. Symptom: `/health`
    worked but `/query` returned 404 (an old spike container). Use `127.0.0.1`, not `localhost`.
11. **Check AI suggestions against your own principles:** a suggested guardrail model for refusal detection
    was technically viable but contradicted ADR-003. Recorded decisions exist to catch exactly this.
12. **A safety check that always passes is worse than none:** a pre-commit grep for `.env` used a regex that
    could never match the `git add --dry-run` output format, so it always printed "OK". **Test the check
    itself with a known-bad input.**
13. **Fail closed applies to auth too:** the first token check skipped verification when the token was unset
    — fail open. The project's core principle had to be applied consistently beyond the RAG pipeline.
14. **A test set phrased like the documents overstates quality:** every query used to set the threshold used
    corpus terminology. The first realistic question from a real session — with an instruction appended —
    was refused. Measured quality is only as good as the test set's resemblance to real use.
