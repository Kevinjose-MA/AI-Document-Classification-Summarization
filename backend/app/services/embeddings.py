"""
Semantic embedding model (sentence-transformers) used by document chat and HackRx.

Memory: importing sentence_transformers/transformers pulls in torch, which on its own
costs a few hundred MB. These imports used to sit at module top level, and because
app.main, api/documents.py, services/retriever.py and services/prompts.py import this
module, torch was loaded at application startup even if no one ever used chat. They are
now imported inside the loader functions, so the cost is paid on first real use only.
The model, its outputs and the public functions are unchanged.
"""
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # type hints only; never executed at runtime
    from sentence_transformers import SentenceTransformer


EMBEDDING_MODEL_NAME = "sentence-transformers/all-MiniLM-L12-v2"


@lru_cache(maxsize=1)
def get_embedding_model() -> "SentenceTransformer":
    """Load the embedding model (and torch) only when retrieval actually needs it."""
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(EMBEDDING_MODEL_NAME)


@lru_cache(maxsize=1)
def get_tokenizer():
    """Load the tokenizer lazily for prompt/context trimming."""
    from transformers import AutoTokenizer
    return AutoTokenizer.from_pretrained(EMBEDDING_MODEL_NAME)


def encode_texts(texts, **kwargs):
    return get_embedding_model().encode(texts, **kwargs)


def count_tokens(text: str) -> int:
    return len(get_tokenizer().tokenize(text))
