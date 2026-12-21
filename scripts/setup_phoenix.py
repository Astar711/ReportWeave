"""为 Compose 内的 Phoenix 初始化独立角色、数据库与本地凭据。"""
import secrets
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql
from reportweave.infrastructure.database.settings import DatabaseSettings


def setup():
    """可重复运行，绝不覆盖已有角色密码或业务库。"""
    settings = DatabaseSettings.load()
    if settings.host not in {"localhost", "127.0.0.1"}:
        raise ValueError("仅支持本地开发库")
    env = Path(".env.phoenix")
    if not env.exists():
        with env.open("x", encoding="utf8") as stream:
            print("RW_PHOENIX_PASSWORD=" + secrets.token_hex(32), file=stream)
    values = dotenv_values(env)
    with env.open("a", encoding="utf8") as stream:
        for name in ("RW_PHOENIX_ADMIN_PASSWORD", "RW_PHOENIX_SECRET", "RW_PHOENIX_BOOTSTRAP"):
            if not values.get(name):
                print(name + "=" + secrets.token_hex(32), file=stream)
    secret = values["RW_PHOENIX_PASSWORD"]
    with psycopg.connect(host=settings.host, port=settings.port, user=settings.user,
                         dbname=settings.name, password=settings.password.get_secret_value(),
                         autocommit=True) as db:
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='rw_phoenix'").fetchone():
            db.execute(sql.SQL("CREATE ROLE rw_phoenix LOGIN PASSWORD {}").format(sql.Literal(secret)))
        if not db.execute("SELECT 1 FROM pg_database WHERE datname='rw_phoenix'").fetchone():
            db.execute("CREATE DATABASE rw_phoenix OWNER rw_phoenix")
    with psycopg.connect(host=settings.host, port=settings.port, user="rw_phoenix",
                         dbname="rw_phoenix", password=secret) as check:
        check.execute("SELECT 1")


def provision():
    """仅在本机通过管理凭据签发专用 API Key，重复启动复用原值。"""
    import requests
    env = Path(".env.phoenix")
    values = dotenv_values(env)
    if values.get("RW_PHOENIX_API_KEY"):
        return
    response = requests.post("http://127.0.0.1:6006/v1/system/api_keys", timeout=10,
                             headers={"Authorization": "Bearer " + values["RW_PHOENIX_BOOTSTRAP"]},
                             json={"data": {"name": "ReportWeave"}})
    response.raise_for_status()
    with env.open("a", encoding="utf8") as stream:
        print("RW_PHOENIX_API_KEY=" + response.json()["data"]["key"], file=stream)


if __name__ == "__main__":
    import sys
    if "--provision" in sys.argv:
        provision()
    else:
        setup()
