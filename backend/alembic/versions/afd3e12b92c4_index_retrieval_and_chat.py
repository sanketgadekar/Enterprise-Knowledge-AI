"""Index retrieval and chat history, and persist answer sources."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "afd3e12b92c4"
down_revision = "903d105e8fff"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "ix_document_chunks_search",
        "document_chunks",
        [sa.text("to_tsvector('english'::regconfig, content)")],
        postgresql_using="gin",
    )
    op.create_index(
        "ix_chat_messages_session_created", "chat_messages", ["session_id", "created_at"]
    )
    op.add_column("chat_messages", sa.Column("sources", JSONB(), nullable=True))


def downgrade():
    op.drop_column("chat_messages", "sources")
    op.drop_index("ix_chat_messages_session_created", table_name="chat_messages")
    op.drop_index("ix_document_chunks_search", table_name="document_chunks")
