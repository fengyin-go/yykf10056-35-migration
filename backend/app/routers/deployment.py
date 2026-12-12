"""部署核验联接口：主备角色、实际办理地址、排队提交追踪与切换管理。

只读核验（状态/节点/排队列表）对页面开放；接管、退位、重投、作废等管理动作
必须携带部署令牌（WORKBENCH_DEPLOY_TOKEN），即“原办理凭据”。
"""
from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException

from app.config import settings
from app.deployment import OUTBOX_FAILED, coordinator

router = APIRouter(prefix="/api/deployment", tags=["部署核验联"])


def require_token(x_deploy_token: str | None) -> None:
    if not settings.deploy_token:
        raise HTTPException(
            status_code=503,
            detail="服务端未配置 WORKBENCH_DEPLOY_TOKEN，部署管理动作不可用",
        )
    if x_deploy_token != settings.deploy_token:
        raise HTTPException(status_code=401, detail="部署令牌无效，管理动作被拒绝")


@router.get("/status")
def status():
    """核验联：当前实例角色、实际接收写入的主实例与其办理服务地址。"""
    return coordinator.status()


@router.get("/nodes")
def nodes():
    return {"ok": True, "nodes": coordinator.status()["nodes"]}


@router.get("/outbox")
def outbox(status_filter: str | None = None):
    """排队提交追踪：凭返回的编号查每笔提交处于 queued/done/failed/discarded。"""
    items = coordinator.list_outbox(status_filter)
    return {
        "ok": True,
        "total": len(items),
        "items": items,
    }


@router.get("/outbox/{outbox_id}")
def outbox_item(outbox_id: int):
    item = coordinator.get_outbox(outbox_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"排队提交 {outbox_id} 不存在")
    return item


@router.post("/takeover")
def takeover(x_deploy_token: str | None = Header(default=None)):
    """中断一次切换并恢复：凭令牌让本实例成为唯一有写入资格的主实例。"""
    require_token(x_deploy_token)
    return coordinator.take_over()


@router.post("/stepdown")
def stepdown(x_deploy_token: str | None = Header(default=None)):
    require_token(x_deploy_token)
    return coordinator.step_down()


@router.post("/outbox/{outbox_id}/retry")
def retry(outbox_id: int, x_deploy_token: str | None = Header(default=None)):
    """新一轮启动未能接管时，凭原凭据把失败/卡住的提交重新投回队列继续办理。"""
    require_token(x_deploy_token)
    try:
        return coordinator.retry_outbox(outbox_id)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail=f"排队提交 {outbox_id} 不存在或不是 failed 状态",
        )


@router.post("/outbox/{outbox_id}/discard")
def discard(outbox_id: int, x_deploy_token: str | None = Header(default=None)):
    require_token(x_deploy_token)
    try:
        coordinator.discard_outbox(outbox_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"排队提交 {outbox_id} 不存在")
    return {"ok": True, "message": f"排队提交 {outbox_id} 已作废"}
