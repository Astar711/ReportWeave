"""工作台 API。客户端只提交数据和策略，不提供可执行代码、文件路径或连接信息。"""
from uuid import UUID
from typing import Literal
from reportweave.application.rag import operations

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from reportweave.application.rag.experiment import Experiment
from pydantic import Field, model_validator
from reportweave.application.rag import benchmark

from reportweave.domain.access import Permission
from reportweave.domain.pipelines import PipelineSnapshot
from reportweave.rag.core.configuration import Retrieval, Slicing
from ..dependencies import Services, Token
from ..schemas.base import Input

router = APIRouter(prefix="/rag",tags=["RAG 工作台"])


class Publish(Input):
    profile: UUID
    expected_release: int | None


class Preview(Input):
    document: str = Field(min_length=1,max_length=128)
    page: int = Field(ge=1,le=100000)
    slicing: Slicing


class Debug(Input):
    document: str = Field(min_length=1,max_length=128)
    query: str = Field(min_length=1,max_length=512,pattern=r"\S")
    retrieval: Retrieval


@router.get("/components")
def components(services: Services,token: Token):
    with services.db.sessions() as session:
        services.access.require_permission(session,token,Permission.DOCUMENT)
    from reportweave.rag.core.components import registry
    data = {name:model.model_json_schema()["properties"] for name,model in
            (("slicing",Slicing),("retrieval",Retrieval))}
    data["components"] = registry.catalog()
    data["slicing"]["parser"]["enum"] = [key for key, item in data["components"]["parser"].items()
                                           if item["available"]]
    return data


@router.get("/{library}")
def describe(library: UUID,services: Services,token: Token):
    return services.rag.describe(token,library)


@router.post("/{library}/profiles")
def save(library: UUID,body: PipelineSnapshot,services: Services,token: Token):
    return {"id":services.rag.save(token,library,body)}


@router.post("/{library}/releases")
def publish(library: UUID,body: Publish,services: Services,token: Token):
    return {"id":services.rag.publish(token,library,body.profile,body.expected_release)}


@router.post("/{library}/preview")
def sample(library: UUID,body: Preview,services: Services,token: Token):
    return services.rag.sample(token,library,body)


@router.post("/{library}/debug")
def debug(library: UUID,body: Debug,services: Services,token: Token):
    return services.rag.debug(token,library,body)


@router.post("/{library}/experiments", openapi_extra={"requestBody": {"required": True, "content": {
    "multipart/form-data": {"schema": {"type": "object", "required": ["pdf", "plan"], "properties": {
        "pdf": {"type": "string", "format": "binary"},
        "mineru": {"type": "string", "format": "binary"},
    "archive": {"type": "boolean", "default": False},
    "remember": {"type": "boolean", "default": False},
    "plan": {"type": "string", "description": "JSON 实验配置"},
    }}}}}})
async def experiment(library: UUID, services: Services, token: Token, request: Request):
    """鉴权后才读表单。单进程仅接收一个实验，限制临时文件和 GPU 排队。"""
    workbench = services.rag
    await run_in_threadpool(workbench.authorize_trial, token, library)
    limit = 32 * 1024 * 1024
    if "transfer-encoding" in request.headers or not 0 < int(request.headers.get("content-length", "0")) <= limit + 8 * 1024 * 1024 + 65536:
        raise HTTPException(413, "请上传不超过 32 MiB 的 PDF")
    if not workbench.trial_lock.acquire(blocking=False):
        raise HTTPException(429, "已有实验运行中，请稍后重试")
    try:
        async with request.form(max_files=2, max_fields=3, max_part_size=32768) as form:
            pdf, raw = form.get("pdf"), form.get("plan")
            if not isinstance(pdf, UploadFile) or not isinstance(raw, str):
                raise ValueError("缺少文件或实验配置")
            plan = Experiment.model_validate_json(raw)
            export = form.get("mineru")
            if plan.slicing.parser == "mineru":
                if not isinstance(export, UploadFile) or not export.size or export.size > 8 * 1024 * 1024:
                    raise HTTPException(422, "请提供 8 MiB 以内的 MinerU Content List JSON")
                plan._export = await export.read()
            archive = form.get("archive") == "true"
            remember = form.get("remember") == "true"
            data = await pdf.read(limit + 1)
            if len(data) > limit:
                raise HTTPException(413, "文件超限")
        if archive:
            from reportweave.application.rag.operations import ingest
            return await run_in_threadpool(ingest, workbench, token, library, data, plan)
        result = await run_in_threadpool(workbench.experiment, token, library, data, plan)
        if remember:
            from reportweave.application.rag.operations import record
            await run_in_threadpool(record, workbench, token, library, "upload", plan, result, [])
        return result
    finally:
        workbench.trial_lock.release()


class BuildRequest(Input):
    profile: UUID


@router.post("/{library}/builds", status_code=202)
def enqueue(library: UUID, body: BuildRequest, services: Services, token: Token):
    return {"version": services.rag.builds.enqueue(token, library, body.profile)}


@router.get("/{library}/builds")
def builds(library: UUID, services: Services, token: Token):
    return services.rag.builds.history(token, library)


@router.post("/{library}/builds/{key}/cancel")
def cancel_build(library: UUID, key: UUID, services: Services, token: Token):
    services.rag.builds.cancel(token, library, key)
    return {"status": "cancelled"}


class Benchmark(Input):
    index_version: str = Field(min_length=1, max_length=128)
    dataset: str = Field(pattern=r"^[a-f0-9]{64}$")
    cases: list[str] = Field(min_length=1, max_length=30)
    strategies: dict[str, Retrieval] = Field(min_length=1, max_length=3)
    k: int = Field(ge=1, le=20, strict=True)

    @model_validator(mode="after")
    def check_scope(self):
        if len(set(self.cases)) != len(self.cases) or any(
                not name.strip() or len(name) > 96 or plan.result_limit < self.k
                for name, plan in self.strategies.items()):
            raise ValueError("题号重复或 K 超出方案上限")
        return self


@router.get("/{library}/benchmark")
def benchmark_catalog(library: UUID, services: Services, token: Token):
    return benchmark.catalog(services.rag, token, library)


@router.post("/{library}/benchmark")
def benchmark_run(library: UUID, body: Benchmark, services: Services, token: Token):
    workbench = services.rag
    workbench.authorize_trial(token, library)
    if not workbench.trial_lock.acquire(blocking=False):
        raise HTTPException(429, "已有实验运行中，请稍后重试")
    try:
        return benchmark.evaluate(workbench, token, library, body)
    finally:
        workbench.trial_lock.release()


@router.get("/{library}/history")
def experiments(library: UUID, services: Services, token: Token):
    return operations.history(services.rag, token, library)


@router.get("/{library}/history/{key}")
def detail(library: UUID, key: UUID, services: Services, token: Token):
    return operations.history(services.rag, token, library, key)


@router.delete("/{library}/history/{key}")
def remove(library: UUID, key: UUID, services: Services, token: Token):
    return operations.history(services.rag, token, library, key, delete=True)


class ChangeIndex(Input):
    target: str = Field(pattern="^[0-9a-f]{32}$")
    expected: str = Field(pattern="^[0-9a-f]{32}$")
    operation: Literal["activate", "rollback", "inspect", "retire"]


@router.get("/{library}/lifecycle")
def pointers(library: UUID, services: Services, token: Token):
    return operations.lifecycle(services.rag, token, library)


@router.post("/{library}/lifecycle")
def change(library: UUID, body: ChangeIndex, services: Services, token: Token):
    return operations.lifecycle(services.rag, token, library, body)
