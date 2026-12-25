# Working agreement for AI agents

A RAG demo over Hong Kong AML guidelines. Read `README.md` first, then the relevant entries in
`docs/ARCHITECTURE_DECISIONS.md` before changing behaviour.

## Workflow

- Reply to Brian in Traditional Chinese. Code, comments and ADRs are in English.
- One step per branch and pull request. Keep the diff small and explain it.
- Never merge, deploy, or push to `main`. Brian reviews, merges and deploys.
- Use Brian's GitHub noreply email for commits. No `Co-Authored-By` lines or session links.
- This repository is public: no keys, tokens, AWS account IDs or private emails.
- If the code does not match the plan you were given, stop and say so.

## Checks

    pip install -r requirements-dev.txt
    python -m pytest
    node --test tests/frontend/app.test.cjs

- Tests must not call Gemini; the free quota is about 20 answers a day. Fake the model.
- A behaviour change needs a test that fails without it.

## Easy to get wrong

- Lower score = closer. Refuse when `top_score > SCORE_THRESHOLD`.
- Never open `.chroma/` directly: Chroma rewrites its files on read. Use `load_vectorstore()`.
- Never log the user's question.
- Citations are rendered from metadata. The model must not write source names or page numbers.
- Every `/query` stream ends with exactly one `done` or `error` event.
- Changing the model, prompt, chunking or threshold needs before and after measurements.
