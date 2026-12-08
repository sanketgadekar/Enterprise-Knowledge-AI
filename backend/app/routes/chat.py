from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth_dependency import get_current_user
from db.models import ChatMessage, ChatSession
from db.session import get_db
from services.rag_service import RAGService
from services.retrieval_service import RetrievalService


router = APIRouter(prefix="/chat", tags=["chat"])


def _session_owner(user):
    return (
        ChatSession.company_id == user["company_id"],
        ChatSession.user_id == user["user_id"],
    )


async def _get_owned_session(db, user, session_id):
    session = await db.scalar(
        select(ChatSession).where(ChatSession.id == session_id, *_session_owner(user))
    )
    if session is None:
        raise HTTPException(status_code=404, detail="Chat session not found.")
    return session


@router.get("/test-retrieval")
async def test_retrieval(
    query: str = Query(min_length=1, max_length=4000),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    context = await RetrievalService.retrieve_context(
        db, current_user["company_id"], query, top_k=5
    )
    return {"query": query, "retrieved_chunks": context, "count": len(context)}


@router.post("/")
async def chat(
    query: str = Query(min_length=1, max_length=4000),
    session_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    query = query.strip()
    if not query:
        raise HTTPException(status_code=422, detail="Enter a question.")

    if session_id is not None:
        await _get_owned_session(db, current_user, session_id)
    else:
        session = ChatSession(
            company_id=current_user["company_id"],
            user_id=current_user["user_id"],
            title=query[:50],
        )
        db.add(session)
        await db.flush()
        session_id = session.id

    result = await RAGService.generate_answer(
        db, current_user["company_id"], query, session_id
    )
    return {"session_id": str(session_id), **result}


@router.get("/sessions")
async def list_sessions(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    sessions = await db.scalars(
        select(ChatSession).where(*_session_owner(current_user))
        .order_by(ChatSession.created_at.desc())
    )
    return [
        {"session_id": str(session.id), "title": session.title, "created_at": session.created_at}
        for session in sessions
    ]


@router.get("/sessions/{session_id}")
async def get_session_messages(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await _get_owned_session(db, current_user, session_id)
    messages = await db.scalars(
        select(ChatMessage).where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at, ChatMessage.id)
    )
    return [
        {
            "role": msg.role,
            "content": msg.content,
            "created_at": msg.created_at,
            "sources": msg.sources or [],
        }
        for msg in messages
    ]


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    await db.execute(
        delete(ChatSession).where(ChatSession.id == session_id, *_session_owner(current_user))
    )
    await db.commit()
    return {"message": "Session deleted successfully"}
