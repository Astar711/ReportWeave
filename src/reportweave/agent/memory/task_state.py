"""Field-level task state. Carried values are references, never copied into an unrelated answer."""


def restore(state, allowed, blocked):
    """Resolve only direct, authorized field origins. Missing or revoked values stay absent."""
    fields, sources = {}, {}
    if state and not blocked.intersection(state.depends):
        for key, rid in state.sources.items():
            row = allowed.get(rid)
            old = row.memory.state if row and row.memory else None
            if not old or rid in blocked or old.sources.get(key) != rid:
                continue
            if blocked.intersection(old.depends) or key not in old.fields:
                continue
            fields[key], sources[key] = old.fields[key], rid
    return state.model_copy(update=dict(fields=fields, sources=sources,
                                        depends=state.depends if sources else ()))


def reduce_state(previous, turn, delta, delivery, codes, task, dependencies, invalidated, hold):
    """A topic switch preserves a session preference. A side turn leaves the primary task intact."""
    current = previous if hold else previous.project(turn.run_id, delta, delivery, codes, task, dependencies)
    sources = current.sources.copy()
    if delta.transition == "switch" and delta.preference is None and "preference" in previous.sources:
        sources["preference"] = previous.sources["preference"]
    if invalidated.intersection(current.depends):
        return type(previous)()
    sources = {k: rid for k, rid in sources.items() if rid not in invalidated}
    local = {k: current.fields[k] for k, rid in sources.items() if rid == turn.run_id}
    return current.model_copy(update=dict(fields=local, sources=sources))


def recovery_tool(life):
    def restore_task(turn: int) -> str:
        """若用户要求恢复旧任务，指定可见历史轮号。恢复其任务字段，不恢复旧权限或失效约定。"""
        import json
        owner = life.owner
        if life.restored or life.pending or life.corrected or turn not in life.visible:
            return "请先确认可见轮号，本轮只允许一次修订。"
        row = next((t for t in owner.available.values() if owner.order[t.run_id] == turn), None)
        if not row or not row.memory or not row.memory.state or not life.valid(row):
            return "该轮无可恢复的任务。"
        # An authorized lookup can extend the request beyond the initial snapshot.
        available = {**life.allowed, **owner.available}
        state = restore(row.memory.state, available, life.blocked)
        data = {k: v for k,v in state.fields.items() if k not in ("documents", "preference")}
        if not data:
            return "未找到有效任务，请回读或澄清。"
        # A previous task cannot replace a newer session-wide preference.
        fields = {k:v for k,v in state.fields.items() if k != "preference"}
        sources = {k:v for k,v in state.sources.items() if k != "preference"}
        if "preference" in life.state.fields:
            fields["preference"] = life.state.fields["preference"]
            sources["preference"] = life.state.sources["preference"]
        life.state = state.model_copy(update=dict(fields=fields, sources=sources))
        life.delta = life.delta.model_copy(update=dict(transition="follow", use_state=True))
        life.corrected, life.restored = True, turn
        life.context["上次任务"] = data
        owner.used.add(row.run_id)
        origins = {r for k,r in sources.items() if k in data}
        life.origins.extend(available[r] for r in origins)
        return json.dumps(dict(turn=turn, task=data, sources=sorted(owner.trace.numbers(origins))), ensure_ascii=False)
    return restore_task
