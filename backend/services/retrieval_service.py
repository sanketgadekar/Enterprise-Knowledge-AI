from collections import defaultdict
import re
from uuid import UUID

from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Document, DocumentChunk
from embeddings.factory import get_embedding_model
from vector_store.factory import get_vector_store


CANDIDATE_LIMIT = 20
RANK_OFFSET = 20
SEARCH_CONFIG = literal_column("'english'::regconfig")


def _fuse_ranks(*rankings):
    scores = defaultdict(float)
    for ranking in rankings:
        for rank, chunk_id in enumerate(dict.fromkeys(ranking), start=1):
            scores[chunk_id] += 1 / (RANK_OFFSET + rank)
    return sorted(scores, key=scores.get, reverse=True)


class RetrievalService:

    @staticmethod
    async def retrieve_context(
        db: AsyncSession,
        company_id: UUID,
        query: str,
        top_k: int = 6,
    ) -> list[dict]:
        if top_k <= 0 or not query.strip():
            return []

        search_size = max(CANDIDATE_LIMIT, top_k)
        embedding = await get_embedding_model().embed_query(query)
        vector_hits = await get_vector_store().similarity_search(
            f"company_{company_id}", embedding, search_size
        )

        vector_ids = []
        for hit in vector_hits:
            chunk_id = (hit.get("metadata") or hit).get("chunk_id")
            try:
                vector_ids.append(UUID(str(chunk_id)))
            except (ValueError, TypeError):
                continue

        # Use PostgreSQL as the source of truth for both search paths.
        eligible_chunks = (
            select(DocumentChunk, Document.filename)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.company_id == company_id,
                Document.company_id == company_id,
                Document.status == "completed",
            )
        )
        rows = {}
        if vector_ids:
            result = await db.execute(
                eligible_chunks.where(DocumentChunk.id.in_(vector_ids))
            )
            rows.update((chunk.id, (chunk, filename)) for chunk, filename in result)

        lexical_ids = []
        terms = list(dict.fromkeys(re.findall(r"[^\W_]+", query.lower())))[:48]
        if terms:
            # OR allows partial matches. Rank favors chunks covering more terms.
            tsquery = func.websearch_to_tsquery(
                SEARCH_CONFIG, " OR ".join(f'"{term}"' for term in terms)
            )
            text_vector = func.to_tsvector(SEARCH_CONFIG, DocumentChunk.content)
            rank = func.ts_rank_cd(text_vector, tsquery)
            result = await db.execute(
                eligible_chunks.where(text_vector.op("@@")(tsquery))
                .order_by(rank.desc(), DocumentChunk.id)
                .limit(search_size)
            )
            for chunk, filename in result:
                lexical_ids.append(chunk.id)
                rows[chunk.id] = (chunk, filename)

        ranked_ids = _fuse_ranks(
            (chunk_id for chunk_id in vector_ids if chunk_id in rows), lexical_ids
        )

        chunks = []
        seen_content = set()
        for chunk_id in ranked_ids:
            chunk, filename = rows[chunk_id]
            normalized = " ".join(chunk.content.split()).casefold()
            if not normalized or normalized in seen_content:
                continue
            seen_content.add(normalized)
            chunks.append({
                "chunk_id": str(chunk.id),
                "document_id": str(chunk.document_id),
                "chunk_index": chunk.chunk_index,
                "filename": filename,
                "content": chunk.content,
            })
            if len(chunks) == top_k:
                break
        return chunks
