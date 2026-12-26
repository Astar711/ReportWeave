"""Shared BGE encoder and exact cosine ranking for ephemeral CLI/evaluation sessions."""
import json
from math import isfinite


class SessionVectors:
    def __init__(self, embed, engine=None):
        self.embed = embed
        self.engine = engine

    def encode(self, text):
        values = [float(v) for v in self.embed(text)]
        if not values or not all(map(isfinite, values)) or not any(values):
            raise ValueError("无效会话向量")
        return json.dumps(values, separators=(",", ":"))

    def rank(self, rows, query, limit=5):
        vectors = {r: t.memory_vector for r,t in rows.items() if t.memory_vector}
        if not vectors:
            return []
        if self.engine is not None:
            with self.engine.connect() as conn:
                return conn.exec_driver_sql("""
                    SELECT rid FROM unnest(%s::text[], %s::text[]) AS source(rid, embedding)
                    ORDER BY embedding::vector <=> %s::vector, rid LIMIT %s
                """, (list(vectors), list(vectors.values()), query, limit)).scalars().all()
        # 本地非 PostgreSQL 后端复用 BGE 的单位向量。
        q = json.loads(query)
        return sorted(vectors, key=lambda r: -sum(a*b for a,b in zip(q, json.loads(vectors[r]), strict=True)))[:limit]
