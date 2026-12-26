"""Session memory is committed with its source turn; existing rows remain readable."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012"
down_revision = "0011"
branch_labels = depends_on = None


def upgrade():
    op.add_column("conversation_turns", sa.Column("memory", JSONB(), nullable=True))
    op.add_column("conversation_turns", sa.Column("memory_vector", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("conversation_turns", "memory_vector")
    op.drop_column("conversation_turns", "memory")
