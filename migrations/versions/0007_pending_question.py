"""后台任务只在运行期间持有原问题，已完成轮次继续使用原表。"""

from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = depends_on = None


def upgrade():
    """兼容旧记录和普通 POST，不回填历史提问。"""
    op.add_column("chat_requests", sa.Column("pending_question", sa.String(), nullable=True))


def downgrade():
    """回退只影响未完成问题的恢复。"""
    op.drop_column("chat_requests", "pending_question")
