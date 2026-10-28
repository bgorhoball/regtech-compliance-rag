from langchain_community.document_loaders import PyPDFDirectoryLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter

docs = PyPDFDirectoryLoader("data/").load()
print(f"Loaded {len(docs)} pages")
print(f"Page-level metadata sample: {docs[0].metadata}")   # Confirm source + page present
print("=" * 50)

splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
chunks = splitter.split_documents(docs)
print(f"Split into {len(chunks)} chunks")
print("=" * 50)

# Spot-check a few chunks
for i in [0, len(chunks)//2, len(chunks)-1]:
    c = chunks[i]
    print(f"--- chunk {i} ---")
    print(f"metadata: {c.metadata}")
    print(f"length: {len(c.page_content)} chars")
    print(f"content: {c.page_content[:200]}...")
    print()

# Chunk length distribution (look for unusually small chunks)
lengths = [len(c.page_content) for c in chunks]
print(f"chunk length — min:{min(lengths)} max:{max(lengths)} avg:{sum(lengths)//len(lengths)}")
