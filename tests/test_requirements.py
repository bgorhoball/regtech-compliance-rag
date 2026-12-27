"""The runtime and ingestion locks must agree: ingestion writes the store the runtime reads (ADR-024)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def pins(filename):
    text = (ROOT / filename).read_text()
    return dict(re.findall(r"^([a-z0-9._-]+)==([^\s;]+)", text, flags=re.MULTILINE))


def test_shared_packages_have_the_same_version_in_both_locks():
    runtime, ingest = pins("requirements.txt"), pins("requirements-ingest.txt")
    shared = runtime.keys() & ingest.keys()
    assert {"chromadb", "langchain-chroma", "langchain-google-genai"} <= shared
    assert {p: runtime[p] for p in shared} == {p: ingest[p] for p in shared}
