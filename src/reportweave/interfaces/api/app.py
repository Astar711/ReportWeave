import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException

from reportweave.application.execution.job_scheduler import JobScheduler
from reportweave.application.execution.job_control import JobControl
from reportweave.application.execution.progress_replay import ProgressReplay
from .dependencies import Services
from .errors import register_errors
from .lifespan import production
from .routes import employees, permissions, authentication, jobs, conversations, knowledge_bases, rag, reports
from .security import LoginLimiter, check_write
from .settings import ApiSettings


def create_app(provider=production, settings: ApiSettings | None = None):
    """通过应用工厂隔离测试和真实环境，默认不加载任何演示身份。"""
    @asynccontextmanager
    async def lifespan(app):
        """所有资源就绪后才接受请求，关闭时由提供方逆序释放。"""
        with provider() as services:
            services.ready()
            app.state.services = services
            services.scheduler = JobScheduler(services.turns, app.state.settings)
            services.jobs = JobControl(services.scheduler)
            services.progress = ProgressReplay(services.jobs, app.state.settings.event_retention)
            stop = asyncio.Event()
            maintenance = asyncio.create_task(services.progress.maintain(stop))
            recovery = asyncio.create_task(services.scheduler.watch(stop))
            try:
                yield
            finally:
                stop.set()
                await asyncio.gather(maintenance, recovery)
                await services.scheduler.close()
                app.state.services = None

    app = FastAPI(title="ReportWeave", lifespan=lifespan,
                  description="写请求请填写 X-Requested-With 为 ReportWeave，通过同源页面发送。")
    app.state.settings = settings or ApiSettings.load()
    app.state.limiter = LoginLimiter(app.state.settings.login_limit)
    register_errors(app)

    @app.middleware("http")
    async def no_store(request, call_next):
        """对话、原页与认证响应不得被共享缓存。"""
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/health/live")
    def live():
        """仅表示 HTTP 进程可响应。"""
        return {"live": True}

    @app.get("/health/ready")
    def ready(services: Services):
        """依赖故障返回不可用，隐藏底层地址和路径。"""
        try:
            services.ready()
        except Exception:
            raise HTTPException(503, "依赖不可用") from None
        return {"ready": True}

    for module in (authentication, employees, permissions, knowledge_bases, rag, reports, conversations, jobs):
        app.include_router(module.router, prefix="/api/v1", dependencies=[Depends(check_write)])
    return app


app = create_app()
