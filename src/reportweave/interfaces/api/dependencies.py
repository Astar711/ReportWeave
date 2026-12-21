from typing import Annotated

from fastapi import Depends, HTTPException, Request

from .security import COOKIE


def resources(request: Request):
    """取当前进程已初始化的资源，禁止回退到 CLI。"""
    return request.app.state.services


def session_token(request: Request) -> str:
    """仅提取 Cookie，认证服务负责判断是否有效及是否需要改密。"""
    value = request.cookies.get(COOKIE)
    if not value or len(value) > 128:
        raise HTTPException(401, "请先登录")
    return value


Services = Annotated[object, Depends(resources)]
Token = Annotated[str, Depends(session_token)]


def job_control(services: Services):
    """仅通过当前应用实例取得任务服务。"""
    return services.jobs


Jobs = Annotated[object, Depends(job_control)]


def progress_replay(services: Services):
    """独立提供进度订阅，避免将任务取消能力交给事件生成器。"""
    return services.progress


Progress = Annotated[object, Depends(progress_replay)]
