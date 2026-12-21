"""access_control

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18 16:01:23.891877

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """建立角色和授权关系，不为任何已有账户分配角色。"""
    op.create_table('permissions',
    sa.Column('code', sa.String(length=64), nullable=False),
    sa.Column('description', sa.String(), nullable=False),
    sa.PrimaryKeyConstraint('code', name=op.f('pk_permissions'))
    )
    op.create_table('roles',
    sa.Column('code', sa.String(length=40), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.PrimaryKeyConstraint('code', name=op.f('pk_roles'))
    )
    op.create_table('role_permissions',
    sa.Column('role_code', sa.String(length=40), nullable=False),
    sa.Column('permission_code', sa.String(length=64), nullable=False),
    sa.ForeignKeyConstraint(['permission_code'], ['permissions.code'], name=op.f('fk_role_permissions_permission_code')),
    sa.ForeignKeyConstraint(['role_code'], ['roles.code'], name=op.f('fk_role_permissions_role_code')),
    sa.PrimaryKeyConstraint('role_code', 'permission_code', name=op.f('pk_role_permissions'))
    )
    op.create_table('user_roles',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('role_code', sa.String(length=40), nullable=False),
    sa.ForeignKeyConstraint(['role_code'], ['roles.code'], name=op.f('fk_user_roles_role_code')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_roles_user_id')),
    sa.PrimaryKeyConstraint('user_id', 'role_code', name=op.f('pk_user_roles'))
    )
    op.create_table('knowledge_base_grants',
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
    sa.Column('granted_by', sa.Uuid(), nullable=False),
    sa.Column('granted_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['granted_by'], ['users.id'], name=op.f('fk_knowledge_base_grants_granted_by')),
    sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_bases.id'], name=op.f('fk_knowledge_base_grants_knowledge_base_id')),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_knowledge_base_grants_user_id')),
    sa.PrimaryKeyConstraint('user_id', 'knowledge_base_id', name=op.f('pk_knowledge_base_grants'))
    )
    # 固定在本次迁移内，未来枚举变化不改变历史版本。
    op.execute("""INSERT INTO roles (code,name) VALUES
        ('employee','普通员工'), ('knowledge_admin','资料管理员'), ('system_admin','系统管理员')""")
    op.execute("""INSERT INTO permissions (code,description) VALUES
        ('chat:ask','问答'), ('report:read','原页'), ('knowledge:create','创建知识库'),
        ('knowledge:update','编辑知识库'), ('knowledge:archive','归档知识库'),
        ('document:manage','管理资料'), ('user:manage','员工管理'),
        ('role:assign','分配角色'), ('access:grant','资料授权')""")
    op.execute("""INSERT INTO role_permissions (role_code,permission_code) VALUES
        ('employee','chat:ask'), ('employee','report:read'),
        ('knowledge_admin','knowledge:create'), ('knowledge_admin','knowledge:update'),
        ('knowledge_admin','knowledge:archive'), ('knowledge_admin','document:manage'),
        ('system_admin','user:manage'), ('system_admin','role:assign'), ('system_admin','access:grant')""")


def downgrade() -> None:
    """按外键顺序移除权限关系。"""
    op.drop_table('knowledge_base_grants')
    op.drop_table('user_roles')
    op.drop_table('role_permissions')
    op.drop_table('roles')
    op.drop_table('permissions')
