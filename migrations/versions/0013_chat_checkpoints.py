"""Durable background chat attempts. Existing tasks keep their original lease semantics."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013"
down_revision = "0012"
branch_labels = depends_on = None


def upgrade():
    table = "chat_requests"
    op.add_column(table, sa.Column("login_id", sa.Uuid(), sa.ForeignKey("auth_sessions.id")))
    op.add_column(table, sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"))
    for name in ("deadline", "queue_deadline", "recover_until"):
        op.add_column(table, sa.Column(name, sa.DateTime(timezone=True)))
    for name in ("checkpoint", "spend"):
        op.add_column(table, sa.Column(name, JSONB()))


def downgrade():
    for name in ("spend", "checkpoint", "recover_until", "queue_deadline", "deadline", "attempt", "login_id"):
        op.drop_column("chat_requests", name)
