"""users_and_knowledge_bases

Revision ID: 0001
Revises:
Create Date: 2026-12-18 14:04:21.249057

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """按外键顺序创建员工、知识库和版本关联表。"""
    op.create_table('users',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.String(length=20), server_default='active', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('username', sa.String(length=64), nullable=False),
    sa.Column('display_name', sa.String(length=100), nullable=False),
    sa.Column('password_hash', sa.String(), nullable=False),
    sa.Column('must_change_password', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("btrim(password_hash) <> ''", name='ck_users_hash'),
    sa.CheckConstraint("btrim(username) <> ''", name='ck_users_name'),
    sa.CheckConstraint("status IN ('active', 'disabled')", name='ck_users_status'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    sa.UniqueConstraint('username', name=op.f('uq_users_username'))
    )
    op.create_table('knowledge_bases',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('status', sa.String(length=20), server_default='active', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('name', sa.String(length=150), nullable=False),
    sa.Column('description', sa.String(), server_default='', nullable=False),
    sa.Column('created_by', sa.Uuid(), nullable=False),
    sa.CheckConstraint("btrim(name) <> ''", name='ck_knowledge_bases_name'),
    sa.CheckConstraint("status IN ('active', 'archived')", name='ck_knowledge_bases_status'),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_knowledge_bases_created_by')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_knowledge_bases')),
    sa.UniqueConstraint('name', name=op.f('uq_knowledge_bases_name'))
    )
    op.create_table('knowledge_base_documents',
    sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
    sa.Column('document_version_id', sa.String(), nullable=False),
    sa.Column('added_by', sa.Uuid(), nullable=False),
    sa.Column('added_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['added_by'], ['users.id'], name=op.f('fk_knowledge_base_documents_added_by')),
    sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_bases.id'], name=op.f('fk_knowledge_base_documents_knowledge_base_id')),
    sa.PrimaryKeyConstraint('knowledge_base_id', 'document_version_id', name=op.f('pk_knowledge_base_documents'))
    )


def downgrade() -> None:
    """逆序删除表，降级会移除业务数据。"""
    op.drop_table('knowledge_base_documents')
    op.drop_table('knowledge_bases')
    op.drop_table('users')
