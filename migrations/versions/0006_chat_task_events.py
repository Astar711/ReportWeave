"""独立订阅只保存阶段和时间。"""

from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = depends_on = None


def upgrade():
    """旧 POST 请求不分配公开任务标识。"""
    op.add_column("chat_requests", sa.Column("task_id", sa.Uuid(), unique=True))
    op.add_column("chat_requests", sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("chat_requests", sa.Column("last_seq", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "chat_task_events",
        sa.Column("request_id", sa.BigInteger(), sa.ForeignKey("chat_requests.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_chat_events_age", "chat_task_events", ["created_at"])


def downgrade():
    """仅撤销工作台字段和事件。"""
    op.drop_table("chat_task_events")
    for column in ("last_seq", "cancel_requested", "task_id"):
        op.drop_column("chat_requests", column)
