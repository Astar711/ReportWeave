"""失败尝试没有正式轮次，独立保存运行标识与受控原因码。"""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = depends_on = None


def upgrade():
    """兼容历史任务，旧请求不伪造诊断数据。"""
    for name in ("trace_id", "attempted_run_id", "failure_code"):
        op.add_column("chat_requests", sa.Column(name, sa.String(), nullable=True))
    op.create_index("ix_chat_requests_trace_id", "chat_requests", ["trace_id"])


def downgrade():
    """移除观测元数据，保留问答本身。"""
    op.drop_index("ix_chat_requests_trace_id", table_name="chat_requests")
    for name in ("trace_id", "attempted_run_id", "failure_code"):
        op.drop_column("chat_requests", name)
