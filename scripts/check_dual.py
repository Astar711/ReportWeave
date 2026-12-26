"""Compare source and restored business data without printing any row values."""
from collections import Counter
import psycopg
from psycopg import sql
from reportweave.infrastructure.database.settings import DatabaseSettings


def verify():
    params=DatabaseSettings.load().url().translate_connect_args(username="user", database="dbname")
    if int(params["port"])==55432:
        raise ValueError("specify the target port")
    with psycopg.connect(**{**params,"port":55432}) as source, psycopg.connect(**params) as target:
        for db in (source,target):
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute("SET TIME ZONE 'UTC'")
        print(target.execute("SELECT extname,extversion FROM pg_extension WHERE extname IN ('vector','pg_search')").fetchall())
        if target.execute("SELECT version_num FROM alembic_version").fetchone()!=("0011",):
            raise ValueError("schema")
        tables=source.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename!='alembic_version'").fetchall()
        for table, in tables:
            query=sql.SQL("SELECT md5(to_jsonb(t)::text) FROM public.{} t").format(sql.Identifier(table))
            a,b=[Counter(db.execute(query).fetchall()) for db in (source,target)]
            if a!=b:
                raise ValueError(table)
            print(table,a.total())
        print("verified tables",len(tables))


if __name__=="__main__":
    verify()
