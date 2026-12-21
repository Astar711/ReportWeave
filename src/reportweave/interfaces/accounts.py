"""仅部署给可信运维人员的本地命令，密码不经命令行参数传入。"""

from contextlib import contextmanager
from uuid import UUID

import typer
from sqlalchemy.exc import SQLAlchemyError

from reportweave.application.identity.user_management import UserManagement
from reportweave.infrastructure.database.connection import Database
from reportweave.infrastructure.database.settings import DatabaseSettings

app = typer.Typer(no_args_is_help=True, help="本地员工账户管理")


@contextmanager
def _service():
    """为单次命令管理连接池，避免将数据库异常详情输出到终端。"""
    try:
        settings = DatabaseSettings.load()
    except ValueError:
        raise typer.BadParameter("请检查数据库配置") from None
    db = Database(settings)
    try:
        yield UserManagement(db)
    except (LookupError, ValueError, PermissionError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    except SQLAlchemyError:
        typer.echo("数据库操作失败，请检查服务与迁移版本", err=True)
        raise typer.Exit(1) from None
    finally:
        db.close()


def _password() -> str:
    """隐藏输入并二次确认临时密码。"""
    return typer.prompt("临时密码", hide_input=True, confirmation_prompt=True)


@app.command()
def create(username: str, display_name: str):
    """创建员工并输出管理操作所需的 UUID。"""
    with _service() as service:
        user = service.create_user(username, display_name, _password())
        typer.echo(f"已创建 {user.id}")


@app.command()
def disable(user_id: UUID):
    """禁用员工并强制全端退出。"""
    with _service() as service:
        service.disable_user(user_id)
        typer.echo("已禁用")


@app.command()
def enable(user_id: UUID):
    """恢复登录资格。"""
    with _service() as service:
        service.enable_user(user_id)
        typer.echo("已启用")


@app.command("reset-password")
def reset_password(user_id: UUID):
    """重置临时密码，下次登录必须改密。"""
    with _service() as service:
        service.reset_password(user_id, _password())
        typer.echo("已重置")


@app.command("bootstrap-admin")
def bootstrap_admin(user_id: UUID):
    """仅在首次部署时为已有员工初始化系统管理员。"""
    from reportweave.application.authorization.access_policy import AccessPolicy

    with _service() as service:
        AccessPolicy(service.db).roles.bootstrap_admin(user_id)
        typer.echo("已初始化系统管理员")
