from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_chroma import Chroma
from dotenv import load_dotenv

load_dotenv()

embeddings = GoogleGenerativeAIEmbeddings(model="models/gemini-embedding-001", output_dimensionality=768)
vs = Chroma(persist_directory=".chroma", embedding_function=embeddings)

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
