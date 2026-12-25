"""The committed vector store opens with the installed chromadb, and opening it changes nothing.

requirements.txt is unpinned, so this is what fails if a new release cannot read .chroma/.
"""
import hashlib
from pathlib import Path

import pytest

from app.api import rag_chain as rag

STORE = Path(__file__).resolve().parent.parent / ".chroma"


def fingerprint():
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in STORE.rglob("*") if p.is_file()}


def test_committed_store_is_readable_and_left_untouched():
    before = fingerprint()
    vs = rag.load_vectorstore(str(STORE))
    assert vs._collection.count() == 873

    # A stored vector used as the query finds its own chunk at distance 0. No embedding call.
    record = vs._collection.get(limit=1, include=["embeddings", "documents"])
    hits = vs.similarity_search_by_vector_with_relevance_scores(record["embeddings"][0].tolist(), k=5)
    scores = [score for _, score in hits]
    assert hits[0][0].page_content == record["documents"][0]
    assert scores[0] == pytest.approx(0, abs=1e-5)
    assert scores == sorted(scores)
    assert all({"source", "page_label"} <= doc.metadata.keys() for doc, _ in hits)

    assert fingerprint() == before
