import os
import sys

# Repo root on the path, so `python scripts/verify_chroma.py` works from the repo root.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.rag_chain import load_vectorstore

# Opens a private copy, so reading never modifies the committed .chroma/ (ADR-016).
vs = load_vectorstore()

# 1. Count should be exactly 873
print("count:", vs._collection.count())

# 2. Sample a few rows and check metadata
sample = vs.get(limit=3, include=["metadatas", "documents"])
for id_, meta, doc in zip(sample["ids"], sample["metadatas"], sample["documents"]):
    print(id_, "|", meta.get("source"), meta.get("page_label"), "|", doc[:80])

# 3. Real retrieval test (the definitive check that the store works)
# results = vs.similarity_search_with_score("What is customer due diligence?", k=20)
results = vs.similarity_search_with_score("What are the CDD requirements for cryptocurrency mining operations under HKMA?", k=12)

for doc, score in results:
    print(f"score={score:.4f} | {doc.metadata.get('source')} p.{doc.metadata.get('page_label')} | {doc.page_content[:100]}")
