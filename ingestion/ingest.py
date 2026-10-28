import os, time
from langchain_community.document_loaders import PyPDFDirectoryLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_community.vectorstores import Chroma
from dotenv import load_dotenv
from tenacity import retry, stop_after_attempt, wait_exponential


load_dotenv()

def load_pdfs(data_dir: str):
    """Load all PDFs, return list of page-level Documents."""
    pdf_folder_path = "./data"
    loader = PyPDFDirectoryLoader(pdf_folder_path)

    print("Loading PDFs from folder...")
    raw_documents = loader.load()
    print(f"Loaded {len(raw_documents)} total pages across all files.")
    return raw_documents

def chunk_documents(docs):
    """Split pages into chunks (1000/200); page metadata is preserved (ADR-006)."""
    text_splitter = RecursiveCharacterTextSplitter(
        chunk_size=1000,      # Adjust these to test different sizes
        chunk_overlap=200     # Adjust these to test different overlaps
    ).split_documents(docs)
    return text_splitter

def generate_ids(chunks):
    """Stable IDs as source:page:idx, with idx reset per page, so re-chunking one page doesn't shift other IDs (ADR-008)."""
    counters = {}
    ids = []
    for c in chunks:
        key = (c.metadata["source"], c.metadata["page"])
        idx = counters.get(key, 0)
        ids.append(f"{key[0]}:{key[1]}:{idx}")
        counters[key] = idx + 1
    return ids

def build_vectorstore(chunks, persist_dir=".chroma", batch_size=10, sleep_sec=10):
    embeddings = GoogleGenerativeAIEmbeddings(
        model="models/gemini-embedding-001",
        output_dimensionality=768
    )

    ids = generate_ids(chunks)
    assert len(ids) == len(chunks), "Length of ids must match length of chunks"

    vs = Chroma(persist_directory=persist_dir, embedding_function=embeddings)
    existing = set(vs.get()["ids"])
    print(f"already ingested: {len(existing)}")

    for i in range(0, len(chunks), batch_size):
        batch = chunks[i:i + batch_size]
        id_batch = ids[i:i + batch_size]

        if all(id_ in existing for id_ in id_batch):
            print(f"skip {i} to {i+len(batch)} (already ingested)")
            continue

        print(f"Processing {i} to {i + len(batch)} chunks...")
        _add_batch(vs, batch, id_batch)
        time.sleep(sleep_sec)

    return vs


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=10, max=90))
def _add_batch(vs, batch, id_batch):
    """Add one batch with retry; helps with per-minute 429s, not daily quota exhaustion (ADR-008)."""
    vs.add_documents(batch, ids=id_batch)    

if __name__ == "__main__":
    docs = load_pdfs("data")
    chunks = chunk_documents(docs)
    vs = build_vectorstore(chunks)
    print(f"Ingested {len(chunks)} chunks from {len(docs)} pages.")
