"""Compare retrieval scores of a plain question and variants of it (an appended language or format
instruction, the question in Chinese, an off-topic control). Embeddings only, no LLM calls.

Lower score = closer. The gate refuses when the top score is ABOVE the threshold (ADR-009/010).
Run from the repo root: python scripts/diagnose_variants.py
"""
import os
import sys

# Repo root on the path, so the script runs from the repo root without PYTHONPATH.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.rag_chain import load_vectorstore, retrieve, SCORE_THRESHOLD

PAIRS = [
    ("What is customer due diligence?",
     "what is customer due diligence, answer in trad chinese"),
    ("What is customer due diligence?",
     "what is customer due diligence, explain in simple terms"),
    ("What is customer due diligence?",
     "what is customer due diligence, answer in bullet points"),
    ("What is customer due diligence?",
     "什麼是客戶盡職審查？"),
    ("What is customer due diligence?",
     "What is Food Panda？"),
]


def show(vs, q):
    results = retrieve(vs, q, k=5)
    top_score = results[0][1] if results else float("inf")
    refused = top_score > SCORE_THRESHOLD
    print(f"  top={top_score:.4f}  {'REFUSED by gate' if refused else 'passes gate'} (threshold {SCORE_THRESHOLD})")
    for i, (doc, score) in enumerate(results[:3]):
        src = os.path.basename(doc.metadata.get("source", "unknown"))
        page = doc.metadata.get("page_label", "N/A")
        print(f"  [{i + 1}] {src} p.{page} (score {score:.4f})")
    return top_score


if __name__ == "__main__":
    vs = load_vectorstore()
    print("=== RAG Retrieval Diagnosis ===")
    base_scores = {}  # each base question is embedded once
    for base, variant in PAIRS:
        print("-" * 60)
        if base not in base_scores:
            print("base query:", base)
            base_scores[base] = show(vs, base)
        print("variant query:", variant)
        var_score = show(vs, variant)
        print(f"  Delta (variant - base): {var_score - base_scores[base]:+.4f}")
