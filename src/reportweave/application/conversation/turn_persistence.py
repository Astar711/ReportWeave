"""将回答、原文依赖及任务完成状态放在同一提交边界。"""

from reportweave.observability import tracing as obs
from reportweave.domain.access import AccessDenied
from reportweave.infrastructure.database.repositories.conversation_turns import TurnRepository
from reportweave.infrastructure.database.repositories.job_queue import JobQueueRepository


def public_delivery(delivery) -> dict:
    """只保留可回放字段，待核验材料不包含内部工具轨迹或文件路径。"""
    if delivery is None:
        return {}
    return dict(citations=[c.model_dump(mode="json") for c in delivery.citations],
                table=[f.model_dump(mode="json") for f in delivery.table], chart=delivery.chart,
                calculations=list(delivery.calculations),
                facts=[f.model_dump(mode="json") for f in delivery.facts],
                computation_records=[r.model_dump(mode="json") for r in delivery.computation_records],
                point_sources=[[p.model_dump(mode="json") for p in row] for row in delivery.point_sources],
                pending_review=[dict(reason=m.reason, report_year=m.report_year,
                                     document_version_id=m.source.document_version_id,
                                     chunk_id=m.source.chunk_id, text=m.source.text,
                                     pages=[s.pdf_page for s in m.source.sources])
                                for m in delivery.pending_review])


def authorized_commit(history, token, user, key, job):
    """为本轮绑定身份，交付时再取最新授权。"""
    @obs.observed("delivery.commit")
    def commit(caller_id, session_id, turn, delivery):
        """复核实际来源后再提交，拒绝身份替换和跨库引用。"""
        payload = public_delivery(delivery)
        with history.db.sessions.begin() as s:
            owner = history.require_chat_user(s, token)
            scope = history.visible_reports(s, owner)
            sources = {r.document_version_id for r in scope.reports}
            attachments = [*payload.get("citations", []), *payload.get("pending_review", []),
                           *(f["citation"] for key_name in ("table", "facts") for f in payload.get(key_name, []))]
            if (owner != user or str(owner) != caller_id or session_id != str(key)
                    or scope.index_version_id != turn.index_version_id
                    or not turn.document_version_ids <= sources
                    or any(a["document_version_id"] not in turn.document_version_ids for a in attachments)):
                raise AccessDenied("交付来源或身份已变更")
            if job:
                job.check()
            from reportweave.agent.runtime.checkpoint import active
            if journal := active.get():
                from reportweave.application.execution.checkpoints import validate
                from reportweave.infrastructure.database.repositories.conversations import ConversationRepository
                ConversationRepository(s).owned(owner, key, lock=True)
                journal.ready()
                validate(s, history, owner, key, journal.data)
            TurnRepository(s).append(owner, key, turn, payload)
            if job:
                # 租约校验与写入历史必须一起成功，防止崩溃重试产生两轮。
                JobQueueRepository(s).complete(job.number, job.lease, turn.run_id)
                job.check()
    return commit
