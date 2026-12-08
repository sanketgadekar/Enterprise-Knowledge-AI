from asyncio import to_thread
from threading import Lock

from embeddings.models import BaseEmbeddingModel


class LocalEmbeddingModel(BaseEmbeddingModel):
    """Load the shared SentenceTransformers model on first use."""

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        self.model_name = model_name
        self._model = None
        self._load_lock = Lock()

    def _encode(self, texts: list[str]) -> list[list[float]]:
        with self._load_lock:
            if self._model is None:
                from sentence_transformers import SentenceTransformer

                self._model = SentenceTransformer(self.model_name)

        return self._model.encode(texts, convert_to_numpy=True).tolist()

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await to_thread(self._encode, texts)

    async def embed_query(self, text: str) -> list[float]:
        return (await self.embed_documents([text]))[0]
