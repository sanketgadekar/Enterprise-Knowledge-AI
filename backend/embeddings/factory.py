from functools import lru_cache

from core.config import settings
from embeddings.local_model import LocalEmbeddingModel


@lru_cache(maxsize=1)
def get_embedding_model():
    if settings.embedding_model == "local":
        return LocalEmbeddingModel()

    raise ValueError("Unsupported embedding model.")
