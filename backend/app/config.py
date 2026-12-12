"""运行配置：端口、跨域、运行环境、持久卷与部署切换参数。

所有部署相关参数都可用环境变量覆盖，Compose 里通过环境变量注入，
本地直接起服务时沿用 runtime/ 下的默认路径，不影响原有开发方式。
"""
from __future__ import annotations

import os
import socket
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    app_name: str = "农田托管调度台"
    env: str = "local"
    port: int = 8000
    allowed_origins: list[str] = field(
        default_factory=lambda: [
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ]
    )
    page_size_default: int = 20
    page_size_max: int = 200

    # ---- 持久卷与部署核验联 ----
    # SQLite 数据文件位置。Compose 部署把它指到命名卷挂载点 /srv/data，
    # 容器停机重建后同一个卷重新挂回来，数据继续可用。
    db_path: str = field(
        default_factory=lambda: os.environ.get(
            "WORKBENCH_DB", "runtime/workbench.sqlite3"
        )
    )
    # 部署核验令牌：接管/退位/重投等管理动作必须携带，未配置时管理接口拒绝执行。
    deploy_token: str = field(
        default_factory=lambda: os.environ.get("WORKBENCH_DEPLOY_TOKEN", "")
    )
    # 本实例对外的办理服务地址，写入节点表后由核验联返回，供页面/网关定向。
    node_base_url: str = field(
        default_factory=lambda: os.environ.get("WORKBENCH_NODE_URL", "")
    )
    node_name: str = field(
        default_factory=lambda: os.environ.get(
            "WORKBENCH_NODE_NAME", socket.gethostname()
        )
    )
    # 节点身份文件：默认在数据卷内，容器重建可接续；本地多进程演练时可分别指向不同路径。
    identity_file: str = field(
        default_factory=lambda: os.environ.get(
            "WORKBENCH_IDENTITY_FILE", ""
        )
    )
    # 心跳超过该秒数没有更新的节点视为失活，备用节点可接管其主实例角色。
    node_ttl_seconds: int = field(
        default_factory=lambda: _env_int("WORKBENCH_NODE_TTL", 20)
    )
    heartbeat_seconds: float = field(
        default_factory=lambda: _env_float("WORKBENCH_HEARTBEAT_SECONDS", 5)
    )


settings = Settings()
