"""Session-local lexical retrieval and rank fusion. Never call a model here."""
import json
import math
import unicodedata
from collections import Counter

from reportweave.rag.online.contracts import RetrievalHit
from reportweave.rag.online.retrieval.fusion import reciprocal_rank_fusion

POOL = 12


def terms(text):
    """Character pairs preserve Chinese aliases, dates and identifiers without a dictionary."""
    chars = "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())
    return Counter(chars[i:i+2] for i in range(len(chars)-1)) if len(chars)>1 else Counter(chars)


def lexical(query, rows, limit=POOL):
    """BM25 over the authorized session, storing counts only for query terms."""
    wanted = set(terms(query))
    if not wanted:
        return []
    df, docs = Counter(), []
    total = 0
    for rid, question, preview in rows:
        tokens = terms(question[:512] + " " + preview[:240])
        overlap = {w:tokens[w] for w in wanted.intersection(tokens)}
        df.update(overlap.keys())
        size = sum(tokens.values())
        total += size
        docs.append((rid, size, overlap))
    if not total:
        return []
    avg = total / len(docs)
    scores = {}
    for rid, length, tf in docs:
        if tf:
            norm = 1.2 * (.25 + .75 * length / avg)
            scores[rid] = sum(math.log((len(docs)+1)/(df[w]+.5)) * 2.2*n/(n+norm)
                              for w,n in sorted(tf.items()))
    # rows arrive newest first, so ties do not depend on UUIDs.
    return sorted(scores,key=scores.get,reverse=True)[:limit]


def vector(row):
    if not row.memory_vector:
        return ()
    values = json.loads(row.memory_vector)
    norm = math.sqrt(sum(x*x for x in values))
    return tuple(x/norm for x in values) if norm else ()


def fuse(rows, dense, sparse, mode, number, limit=5):
    """Keep all versions in storage. MMR only alters what gets previewed first."""
    channels = {"dense":dense, "bm25":sparse}
    hits = [RetrievalHit(r, name, 0., i) for name,ids in channels.items()
            for i,r in enumerate(ids,1) if r in rows]
    fused = reciprocal_rank_fusion(hits,k=10,limit=2*POOL)
    if not fused:
        return []
    order = {r: t.memory.number if t.memory else 0 for r,t in rows.items()}
    scores = {f.chunk_id: f.rrf_score/fused[0].rrf_score for f in fused}
    if mode == "hybrid":
        return sorted(scores,key=lambda r:(scores[r], order[r]),reverse=True)[:limit]
    # Mild recency prior with a 32-turn half life. No hard cut on age.
    vectors = {r:vector(rows[r]) for r in scores}
    relevance = {r:.95*s + .05*2**(-max(0,number-order[r])/32) for r,s in scores.items()}
    chosen = []
    words = {r:set(terms(rows[r].question+rows[r].answer[:240])) for r in scores}

    def similarity(a,b):
        x,y = vectors[a], vectors[b]
        if x and len(x)==len(y):
            return max(0.,sum(i*j for i,j in zip(x,y)))
        return len(words[a]&words[b])/max(1,len(words[a]|words[b]))

    def priority(r):
        penalty = max((similarity(r,b) for b in chosen),default=0.)
        return (.65*relevance[r]-.35*penalty,order[r])

    while scores and len(chosen)<limit:
        top = max(scores,key=priority)
        chosen.append(top)
        del scores[top]
        # Collapse only full equivalents with identical evidence and access scope.
        for rid in list(scores):
            a,b = rows[top],rows[rid]
            if (a.question,a.answer,a.document_version_ids,a.evidence_refs)==(
                    b.question,b.answer,b.document_version_ids,b.evidence_refs) and not any(
                    t.memory and (t.memory.quote or t.memory.event and t.memory.event.depends)
                    for t in (a,b)):
                del scores[rid]
    return chosen
