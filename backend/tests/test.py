import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.routes.chat import _get_owned_session, get_session_messages
from core.text_splitter import simple_chunk_text
from db.session import engine
from fastapi import HTTPException
from services.rag_service import NO_EVIDENCE, RAGService
from services.retrieval_service import RetrievalService, _fuse_ranks


class RAGTests(unittest.TestCase):
    def test_chunker_respects_boundaries_and_terminates_without_duplicate_tail(self):
        self.assertEqual(simple_chunk_text("word " * 10, 50, 10), [("word " * 10).strip()])
        sample = "First sentence. Second sentence.\n\nThe next paragraph."
        chunks = simple_chunk_text(sample, 35, 8)
        self.assertEqual(chunks[0], "First sentence. Second sentence.")
        self.assertTrue(chunks[-1].endswith("The next paragraph."))
        self.assertTrue(all(0 < len(chunk) <= 35 for chunk in chunks))
        with self.assertRaises(ValueError):
            simple_chunk_text(sample, 10, 10)

    def test_rank_fusion_promotes_shared_and_keyword_only_results(self):
        ranked = _fuse_ranks(["semantic", "shared", "other"], ["identifier", "shared"])
        self.assertEqual(ranked[:3], ["shared", "semantic", "identifier"])

    def test_citations_are_unique_and_unknown_citations_are_rejected(self):
        chunks = [
            dict(chunk_id=str(i), document_id=str(i), chunk_index="0", filename=f"{i}.md", content="Fact")
            for i in range(2)
        ]
        passages, sources = RAGService._build_context(chunks)
        self.assertEqual([p["label"] for p in passages], ["Chunk 1", "Chunk 2"])
        self.assertEqual(
            RAGService._validate_answer("Fact [Chunk 2]", sources),
            ("Fact [Chunk 2]", [sources[1]]),
        )
        self.assertEqual(
            RAGService._validate_answer("Fact [Chunk 9]", sources), (NO_EVIDENCE, [])
        )
        self.assertEqual(
            RAGService._validate_answer("Uncited claim", sources), (NO_EVIDENCE, [])
        )


    def test_normalizes_alternate_model_citation_formats(self):
        sources = [{"citation": "Chunk 1"}, {"citation": "Chunk 2"}]
        for citation in (
            "\u3010Chunk 1\u3011",
            "\u30101\u2020source\u3011",
            "[chunk #01]",
            "[1]",
        ):
            with self.subTest(citation=citation):
                self.assertEqual(
                    RAGService._validate_answer(f"Fact {citation}", sources),
                    ("Fact [Chunk 1]", sources[:1]),
                )
        self.assertEqual(
            RAGService._validate_answer("Fact\u3010Chunk\u202f1\u3011.", sources),
            ("Fact [Chunk 1].", sources[:1]),
        )
        self.assertEqual(
            RAGService._validate_answer("Fact [Chunk 1, Chunk 2]", sources),
            ("Fact [Chunk 1] [Chunk 2]", sources),
        )
        self.assertEqual(
            RAGService._validate_answer("Fact \u3010Chunk 9\u3011", sources), (NO_EVIDENCE, [])
        )


@unittest.skipUnless(os.getenv("RUN_POSTGRES_TESTS") == "1", "requires PostgreSQL")
class PostgresRAGTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await engine.dispose()

    async def test_real_keyword_search_and_company_filtering(self):
        company, other_company = uuid4(), uuid4()
        fixtures = [
            (company, "completed", "The legal team assigned F-402. Its retention period is 90 days."),
            (company, "completed", "Engineering maintains the office equipment inventory."),
            (company, "failed", "F-402 retention period is 800 days."),
            (other_company, "completed", "F-402 retention period is 900 days."),
        ]
        async with engine.connect() as connection, connection.begin():
            await connection.execute(text("""
                CREATE TEMP TABLE documents (
                    id uuid PRIMARY KEY, company_id uuid, filename text, status text
                ) ON COMMIT DROP
            """))
            await connection.execute(text("""
                CREATE TEMP TABLE document_chunks (
                    id uuid PRIMARY KEY, document_id uuid, company_id uuid,
                    content text, chunk_index text, created_at timestamp
                ) ON COMMIT DROP
            """))
            hits = []
            for tenant, status, content in fixtures:
                document_id, chunk_id = uuid4(), uuid4()
                bindings = dict(document_id=document_id, chunk_id=chunk_id, tenant=tenant,
                                status=status, content=content)
                await connection.execute(text("""
                    INSERT INTO documents VALUES (:document_id, :tenant, 'policy.md', :status)
                """), bindings)
                await connection.execute(text("""
                    INSERT INTO document_chunks
                    VALUES (:chunk_id, :document_id, :tenant, :content, '0', now())
                """), bindings)
                hits.append({"metadata": {"chunk_id": str(chunk_id)}})

            embedder = SimpleNamespace(embed_query=AsyncMock(return_value=[0.0]))
            store = SimpleNamespace(similarity_search=AsyncMock(return_value=[hits[2], hits[3], hits[1]]))
            async with AsyncSession(bind=connection) as db:
                with patch("services.retrieval_service.get_embedding_model", return_value=embedder), \
                     patch("services.retrieval_service.get_vector_store", return_value=store):
                    results = await RetrievalService.retrieve_context(
                        db, company, "What is the retention period for F-402?", top_k=2
                    )
            self.assertEqual(len(results), 2)
            self.assertIn("90 days", " ".join(chunk["content"] for chunk in results))
            self.assertTrue(all(chunk["filename"] == "policy.md" for chunk in results))

    async def test_chat_persists_citations_and_enforces_session_ownership(self):
        company, user, session_id = uuid4(), uuid4(), uuid4()
        source = {"citation": "Chunk 1", "filename": "policy.md"}
        async with engine.connect() as connection, connection.begin():
            await connection.execute(text("""
                CREATE TEMP TABLE chat_sessions (
                    id uuid PRIMARY KEY, company_id uuid, user_id uuid, title text,
                    memory_summary text, created_at timestamp
                ) ON COMMIT DROP
            """))
            await connection.execute(text("""
                CREATE TEMP TABLE chat_messages (
                    id uuid PRIMARY KEY, session_id uuid, role text, content text,
                    created_at timestamp, sources jsonb
                ) ON COMMIT DROP
            """))
            await connection.execute(
                text("INSERT INTO chat_sessions VALUES (:id, :company, :owner, 'Chat', NULL, now())"),
                dict(id=session_id, company=company, owner=user),
            )
            async with AsyncSession(bind=connection, expire_on_commit=False) as db:
                await RAGService._save_messages(
                    db, session_id, "How long?", "90 days [Chunk 1]", [source], None
                )
                owner = {"user_id": user, "company_id": company}
                history = await get_session_messages(session_id, db, owner)
                self.assertEqual([message["role"] for message in history], ["user", "assistant"])
                self.assertEqual(history[-1]["sources"], [source])
                with self.assertRaises(HTTPException) as denied:
                    await _get_owned_session(db, {**owner, "user_id": uuid4()}, session_id)
                self.assertEqual(denied.exception.status_code, 404)
