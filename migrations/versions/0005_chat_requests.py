"""增加请求队列、幂等约束和租约，不改动历史问答。"""

from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = depends_on = None


def upgrade():
    """按用户统计频率，按状态筛选有效租约。"""
    op.create_table(
        "chat_requests",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("key_hash", sa.String(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.Column("lease", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("expires", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("run_id", sa.String(), sa.ForeignKey("conversation_turns.run_id", ondelete="SET NULL")),
        sa.UniqueConstraint("conversation_id", "key_hash"),
    )
    op.create_index("ix_chat_active", "chat_requests", ["status", "expires"])
    op.create_index("ix_chat_rate", "chat_requests", ["user_id", "created_at"])


def downgrade():
    """只撤销调度表，保留已交付轮次。"""
    op.drop_table("chat_requests")
