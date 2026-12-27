"""Shared fixtures. No test calls Gemini or AWS: the model is faked and network access is blocked."""
import os
import socket

# Set before main.py is imported. load_dotenv() does not override existing variables, so a
# developer's real .env is never used by the tests.
os.environ["GOOGLE_API_KEY"] = "test-key-not-real"
os.environ["DEMO_TOKEN"] = "test-token"
os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)

import pytest
from langchain_core.documents import Document
from langchain_core.messages import AIMessageChunk
from langchain_core.runnables import RunnableGenerator


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(self, address):
        raise RuntimeError(f"Tests must not use the network (tried {address})")

    monkeypatch.setattr(socket.socket, "connect", blocked)


def make_results(*scores):
    """(Document, score) pairs as Chroma returns them, best match first."""
    pages = ["19", "12", "32", "31", "34"]
    return [
        (Document(page_content=f"CDD text {i}",
                  metadata={"source": "data/AML-2.pdf", "page_label": pages[i]}), score)
        for i, score in enumerate(scores)
    ]


class FakeLLM:
    """Streams the given contents, then optionally fails. Records every prompt it receives."""

    def __init__(self, *contents, error=None):
        self.contents, self.error, self.prompts = contents, error, []

    def runnable(self):
        def generate(inputs):
            for prompt in inputs:
                self.prompts.append(prompt.to_messages())
                for content in self.contents:
                    yield AIMessageChunk(content=content)
                if self.error:
                    raise self.error

        async def agenerate(inputs):
            async for prompt in inputs:
                for chunk in generate([prompt]):
                    yield chunk

        return RunnableGenerator(generate, agenerate)
