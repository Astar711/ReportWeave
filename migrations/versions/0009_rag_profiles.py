"""工作台配置快照和追加式发布历史。"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009"
down_revision = "0008"
branch_labels = depends_on = None


def upgrade():
    op.create_table("rag_profiles",
        sa.Column("id",sa.Uuid(),primary_key=True),
        sa.Column("library_id",sa.Uuid(),sa.ForeignKey("knowledge_bases.id"),nullable=False),
        sa.Column("created_by",sa.Uuid(),sa.ForeignKey("users.id"),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column("index_version",sa.String(),nullable=False),
        sa.Column("digest",sa.String(64),nullable=False),
        sa.Column("config",JSONB(),nullable=False),
        sa.UniqueConstraint("library_id","index_version","digest",name="uq_rag_snapshot"))
    op.create_table("rag_releases",
        sa.Column("id",sa.BigInteger(),primary_key=True),
        sa.Column("profile_id",sa.Uuid(),sa.ForeignKey("rag_profiles.id"),nullable=False),
        sa.Column("created_by",sa.Uuid(),sa.ForeignKey("users.id"),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False))


def downgrade():
    op.drop_table("rag_releases")
    op.drop_table("rag_profiles")
