"""仅允许回收队列创建且未被保护的版本，文件阶段中断可重入。"""
from psycopg import sql
from reportweave.domain.indexes import IndexManifest
from .worker import connect, managed_folder


def retire(db, settings, key, expected, *, apply=False):
    from reportweave.interfaces.runtime import read_manifest, version_gate

    root = settings.output_directory.resolve(strict=True)
    chunks = managed_folder(settings.chunk_directory, key)
    directory = managed_folder(root, key)
    name = "reportweave_" + key.hex
    with version_gate(root), connect(db) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(hashtext('rw.index.worker'))").fetchone()[0]:
            raise ValueError("构建进程仍在使用版本目录")
        current = read_manifest(root)
        previous = root / "previous.txt"
        if current.index_version_id != expected or key.hex in {
                expected, previous.read_text("utf8").strip() if previous.exists() else None}:
            raise ValueError("启动指针已变化或版本受保护")
        with conn.transaction():
            if not conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                                (name,)).fetchone()[0]:
                raise ValueError("版本仍有读者")
            row = conn.execute("SELECT status, manifest FROM rag_builds WHERE id=%s FOR UPDATE", (key,)).fetchone()
            if not row or row[0] not in ("ready", "cancelled", "failed", "retiring"):
                raise ValueError("只允许回收工作台创建且已停止的版本")
            if row[1]:
                manifest = IndexManifest.model_validate(row[1])
                if (manifest.index_version_id != key.hex or manifest.vector.location != name
                        or manifest.facts and manifest.facts.location != name + "_facts"
                        or manifest.lexical.location != name + "_lex"):
                    raise ValueError("索引所有权不匹配")
            path = directory / "manifest.json"
            if path.exists() and (not row[1] or read_manifest(root, key.hex) != manifest):
                raise ValueError("清单与登记不一致")
            for other in root.glob("*/manifest.json"):
                if other == path:
                    continue
                meta = read_manifest(root, other.parent.name)
                if (meta.vector.location == name or meta.lexical.location == name + "_lex"
                        or meta.facts and meta.facts.location == name + "_facts"
                        or any(i.chunk_artifact_path.resolve().is_relative_to(chunks) for i in meta.inputs)):
                    raise ValueError("另一个版本仍引用这些产物")
            files = list(chunks.iterdir()) if chunks.exists() else []
            if any(f.is_symlink() or not f.is_file() or f.suffix != ".json" or not f.stem.isdecimal()
                   for f in files):
                raise ValueError("版本目录存在非托管文件")
            if not apply:
                return len(files)
            if row[1] and row[0] != "retiring":
                conn.execute("SET LOCAL lock_timeout = '3s'")
                if manifest.facts:
                    conn.execute(sql.SQL("DROP TABLE {}").format(sql.Identifier(name + "_facts")))
                conn.execute(sql.SQL("DROP TABLE {}, {}").format(
                    sql.Identifier(name + "_lex"), sql.Identifier(name)))
            conn.execute("UPDATE rag_builds SET status='retiring' WHERE id=%s", (key,))
        path.unlink(missing_ok=True)
        for file in files:
            file.unlink(missing_ok=True)
        for folder in (chunks, directory):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        conn.execute("UPDATE rag_builds SET status='retired' WHERE id=%s", (key,))
        return len(files)
