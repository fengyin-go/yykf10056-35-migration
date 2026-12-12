"""农田托管调度台 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

import contextlib

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.deployment import coordinator
from app.routers import ROUTERS
from app.store import WriteRejectedError, store


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动即参与主备选举，并把写入闸门装到存储层。
    coordinator.start()
    try:
        yield
    finally:
        coordinator.shutdown()


app = FastAPI(title="农田托管调度台", version="1.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(WriteRejectedError)
def write_rejected_handler(request: Request, exc: WriteRejectedError) -> JSONResponse:
    """任何漏网的写尝试都明确告知“仍须等切换”及当前主实例办理地址。"""
    active = exc.active or {}
    return JSONResponse(
        status_code=503,
        content={
            "ok": False,
            "message": str(exc),
            "role": exc.role,
            "active": active,
            "retry_url": active.get("base_url"),
        },
        headers={"X-Workbench-Active-Url": active.get("base_url", "")},
    )


@app.middleware("http")
async def deployment_headers(request: Request, call_next):
    """每个响应都带上部署核验联信息，页面不另查也能知道当前主实例。"""
    response = await call_next(request)
    response.headers["X-Workbench-Node"] = coordinator.node_id
    role, active = coordinator.gate()
    response.headers["X-Workbench-Role"] = role
    response.headers["X-Workbench-Active-Url"] = (active or {}).get("base_url", "")
    return response


@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪，并声明本实例角色。"""
    return {
        "ok": True,
        "app": settings.app_name,
        "modules": len(store.module_names()),
        "node_id": coordinator.node_id,
        "role": coordinator.role,
        "writable": coordinator.role == "active",
        "db_path": str(store.path),
    }


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


# 资源路由含 /api/{module}，必须放在固定路径路由之后注册，
# 否则固定路径会被动态路径抢先匹配。
for module in ROUTERS:
    app.include_router(module.router)
