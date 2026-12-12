"""部署核验联：在共享 SQLite 上协调多个工作台实例的主备角色与写入排队。

设计要点
========
* ``deploy_nodes`` 记录每个实例的心跳与角色。同一时刻只允许一个 ``active``
  （主实例），其余为 ``standby``；心跳超过 TTL 的节点判为失活，备用实例可接管。
* ``store.Store`` 的每次写入先调 :meth:`DeploymentCoordinator.gate`，
  非主实例直接拒绝 —— 切换时即使网关把请求同时导向新旧两个容器，也只有
  拿到主租约的那个能真正落库（单写入者）。
* 备用实例收到的写请求不丢弃，登记进 ``deploy_outbox`` 排队（``queued``），
  业务记录本身完全不变，因此排队中的提交不会被当成“已办”。主实例后台按
  顺序执行这些提交并回写结果，可用原凭据（提交时返回的 outbox id）追查位置。
* 节点身份文件与数据库同处持久卷，容器停机重建后身份与数据一起接续。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from app.config import settings
from app.store import store

ROLE_ACTIVE = "active"
ROLE_STANDBY = "standby"

OUTBOX_QUEUED = "queued"
OUTBOX_DONE = "done"
OUTBOX_FAILED = "failed"
OUTBOX_DISCARDED = "discarded"


class DeploymentCoordinator:
    def __init__(self):
        self.db_path = store.path
        self.data_dir = self.db_path.parent
        # 身份文件默认随数据卷；多实例同机演练时用 WORKBENCH_IDENTITY_FILE 区分。
        identity = settings.identity_file
        self.identity_file = Path(identity) if identity else self.data_dir / "node.identity"
        self.node_id = self._load_or_create_identity()
        self.role = ROLE_STANDBY
        self._task: asyncio.Task | None = None
        self._stopping = False

    # ------------------------------------------------------------------ 身份
    def _load_or_create_identity(self) -> str:
        """节点身份落在持久卷上：容器重建后重新挂载同一卷即可沿用原节点。"""
        if self.identity_file.exists():
            node_id = self.identity_file.read_text(encoding="utf-8").strip()
            if node_id:
                return node_id
        node_id = f"node-{uuid.uuid4().hex[:12]}"
        self.identity_file.write_text(node_id, encoding="utf-8")
        return node_id

    # ------------------------------------------------------------------ 连接
    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=15000")
        return db

    def _init_tables(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS deploy_nodes (
                    node_id TEXT PRIMARY KEY,
                    node_name TEXT NOT NULL,
                    base_url TEXT NOT NULL,
                    role TEXT NOT NULL,
                    last_heartbeat REAL NOT NULL,
                    started_at REAL NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS deploy_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    module TEXT NOT NULL,
                    entry_id INTEGER,
                    action TEXT,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL,
                    origin_node TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    result TEXT
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_outbox_status ON deploy_outbox(status)"
            )

    # ------------------------------------------------------------- 节点/心跳
    def _register(self, db: sqlite3.Connection) -> None:
        now = time.time()
        db.execute(
            """
            INSERT INTO deploy_nodes(node_id, node_name, base_url, role, last_heartbeat, started_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                node_name=excluded.node_name,
                base_url=excluded.base_url,
                last_heartbeat=excluded.last_heartbeat
            """,
            (
                self.node_id,
                settings.node_name,
                settings.node_base_url,
                self.role,
                now,
                now,
            ),
        )

    def _active_node(self, db: sqlite3.Connection) -> sqlite3.Row | None:
        return db.execute(
            "SELECT * FROM deploy_nodes WHERE role=? ORDER BY last_heartbeat DESC LIMIT 1",
            (ROLE_ACTIVE,),
        ).fetchone()

    def _sweep_and_elect(self, db: sqlite3.Connection) -> None:
        """清理失活节点；主实例失活时由在线备用节点接管，始终维持单主。"""
        now = time.time()
        ttl = settings.node_ttl_seconds
        db.execute(
            "DELETE FROM deploy_nodes WHERE node_id != ? AND last_heartbeat < ?",
            (self.node_id, now - ttl),
        )
        active = self._active_node(db)
        if active is not None:
            if active["node_id"] == self.node_id:
                return
            # 主实例心跳过期（网络中断/容器停机）→ 本节点接管。
            if now - active["last_heartbeat"] > ttl:
                db.execute(
                    "UPDATE deploy_nodes SET role=?, last_heartbeat=? WHERE node_id=?",
                    (ROLE_STANDBY, now, active["node_id"]),
                )
                active = None
            else:
                return
        if active is None:
            # 没有主实例：在线节点中按 node_id 稳定选出一个，避免多备用同时抢主。
            candidates = db.execute(
                "SELECT node_id FROM deploy_nodes WHERE last_heartbeat >= ? ORDER BY node_id",
                (now - ttl,),
            ).fetchall()
            eligible = [r["node_id"] for r in candidates] or [self.node_id]
            if self.node_id == min(eligible):
                db.execute(
                    "UPDATE deploy_nodes SET role=?, last_heartbeat=? WHERE node_id=?",
                    (ROLE_ACTIVE, now, self.node_id),
                )
                self.role = ROLE_ACTIVE
            else:
                self.role = ROLE_STANDBY
        else:
            self.role = ROLE_STANDBY

    def _heartbeat_once(self) -> None:
        with closing(self._connect()) as db, db:
            self._register(db)
            self._sweep_and_elect(db)
            # 以库内最终状态为准刷新自身角色，防止分区恢复后继续以主实例自居。
            row = db.execute(
                "SELECT role FROM deploy_nodes WHERE node_id=?", (self.node_id,)
            ).fetchone()
            self.role = row["role"] if row else ROLE_STANDBY

    async def _heartbeat_loop(self) -> None:
        while not self._stopping:
            try:
                await asyncio.to_thread(self._heartbeat_once)
                if self.role == ROLE_ACTIVE:
                    await asyncio.to_thread(self.process_outbox)
            except Exception as exc:  # 心跳异常不能让进程退出
                print(f"[deployment] 心跳/排队处理异常：{exc}", flush=True)
            await asyncio.sleep(settings.heartbeat_seconds)

    # ------------------------------------------------------------- 生命周期
    def start(self) -> None:
        self._init_tables()
        self._heartbeat_once()
        # 把闸门装到存储层：此后所有写操作都要先通过主实例资格校验。
        store.gate = self.gate
        self._task = asyncio.create_task(self._heartbeat_loop())

    def shutdown(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
        # 主动退位，让备用实例尽快接管，不必等 TTL。
        try:
            with closing(self._connect()) as db, db:
                db.execute(
                    "UPDATE deploy_nodes SET role=?, last_heartbeat=? WHERE node_id=?",
                    (ROLE_STANDBY, time.time(), self.node_id),
                )
        except Exception as exc:
            print(f"[deployment] 退位失败（可忽略，TTL 后自动接管）：{exc}", flush=True)

    # ------------------------------------------------------------- 核验联/闸门
    def gate(self) -> tuple[str, dict | None]:
        """供 Store 调用：返回（本节点角色，当前主实例信息）。"""
        try:
            with closing(self._connect()) as db:
                active = self._active_node(db)
                active_info = dict(active) if active else None
                row = db.execute(
                    "SELECT role FROM deploy_nodes WHERE node_id=?", (self.node_id,)
                ).fetchone()
                role = row["role"] if row else ROLE_STANDBY
        except sqlite3.Error:
            # 核验联暂时不可用时保守拒绝写入，避免双主。
            return ROLE_STANDBY, None
        return role, active_info

    def status(self) -> dict[str, Any]:
        """部署核验联只读视图：页面据此确认实际提供服务的数据库与主实例。"""
        with closing(self._connect()) as db:
            active = self._active_node(db)
            nodes = [dict(r) for r in db.execute(
                "SELECT node_id, node_name, base_url, role, last_heartbeat, started_at "
                "FROM deploy_nodes ORDER BY role, node_id"
            )]
            queued = db.execute(
                "SELECT COUNT(*) AS c FROM deploy_outbox WHERE status=?",
                (OUTBOX_QUEUED,),
            ).fetchone()["c"]
        now = time.time()
        return {
            "ok": True,
            "node_id": self.node_id,
            "node_name": settings.node_name,
            "base_url": settings.node_base_url,
            "role": self.role,
            "writable": self.role == ROLE_ACTIVE,
            "db_path": str(self.db_path),
            "active": dict(active) if active else None,
            "nodes": nodes,
            "queued_outbox": queued,
            "server_time": now,
            "ttl_seconds": settings.node_ttl_seconds,
        }

    # ------------------------------------------------------------- 管理动作
    def take_over(self) -> dict[str, Any]:
        """凭部署令牌强制接管为主实例（用于人工中断切换并恢复）。"""
        with closing(self._connect()) as db, db:
            now = time.time()
            self._register(db)
            db.execute(
                "UPDATE deploy_nodes SET role=?, last_heartbeat=? WHERE role=?",
                (ROLE_STANDBY, now, ROLE_ACTIVE),
            )
            db.execute(
                "UPDATE deploy_nodes SET role=?, last_heartbeat=? WHERE node_id=?",
                (ROLE_ACTIVE, now, self.node_id),
            )
            self.role = ROLE_ACTIVE
        return self.status()

    def step_down(self) -> dict[str, Any]:
        """主动退位为备用实例。"""
        with closing(self._connect()) as db, db:
            db.execute(
                "UPDATE deploy_nodes SET role=? WHERE node_id=?",
                (ROLE_STANDBY, self.node_id),
            )
            self.role = ROLE_STANDBY
        return self.status()

    # ------------------------------------------------------------- 排队 Outbox
    def enqueue(
        self,
        *,
        module: str,
        payload: dict[str, Any],
        entry_id: int | None = None,
        action: str | None = None,
    ) -> dict[str, Any]:
        """备用实例上的写请求进入排队；业务行不变，状态保持原样（不会被当成已办）。"""
        now = time.time()
        with closing(self._connect()) as db, db:
            cur = db.execute(
                """
                INSERT INTO deploy_outbox
                    (module, entry_id, action, payload, status, origin_node,
                     created_at, updated_at, attempts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    module,
                    entry_id,
                    action,
                    json.dumps(payload, ensure_ascii=False),
                    OUTBOX_QUEUED,
                    self.node_id,
                    now,
                    now,
                ),
            )
            outbox_id = cur.lastrowid
        return {
            "id": outbox_id,
            "module": module,
            "entry_id": entry_id,
            "action": action,
            "status": OUTBOX_QUEUED,
        }

    def list_outbox(self, status_filter: str | None = None) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            if status_filter:
                rows = db.execute(
                    "SELECT * FROM deploy_outbox WHERE status=? ORDER BY id",
                    (status_filter,),
                ).fetchall()
            else:
                rows = db.execute("SELECT * FROM deploy_outbox ORDER BY id").fetchall()
        items = []
        for r in rows:
            item = dict(r)
            item["payload"] = json.loads(item["payload"])
            if item.get("result"):
                item["result"] = json.loads(item["result"])
            items.append(item)
        return items

    def get_outbox(self, outbox_id: int) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            r = db.execute(
                "SELECT * FROM deploy_outbox WHERE id=?", (outbox_id,)
            ).fetchone()
        if r is None:
            return None
        item = dict(r)
        item["payload"] = json.loads(item["payload"])
        if item.get("result"):
            item["result"] = json.loads(item["result"])
        return item

    def process_outbox(self) -> dict[str, int]:
        """主实例按编号顺序执行排队提交；只处理 queued，失败保留 failed 供追查。

        每项用独立短事务：业务写入发生在 store 自己的连接里，若在同一个长事务中
        再更新 outbox，会被 SQLite 快照隔离挡住，因此逐项提交、逐项刷新连接。
        """
        # 延迟导入避免循环依赖。
        from app.services import service_for

        processed = {"done": 0, "failed": 0}
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM deploy_outbox WHERE status=? ORDER BY id",
                (OUTBOX_QUEUED,),
            ).fetchall()
        for row in rows:
            outbox_id = row["id"]
            module = row["module"]
            payload = json.loads(row["payload"])
            service = service_for(module)
            now = time.time()
            if service is None:
                with closing(self._connect()) as db, db:
                    db.execute(
                        "UPDATE deploy_outbox SET status=?, attempts=attempts+1, "
                        "last_error=?, updated_at=? WHERE id=?",
                        (OUTBOX_FAILED, f"未知业务模块：{module}", now, outbox_id),
                    )
                processed["failed"] += 1
                continue
            try:
                if row["action"]:
                    entry, message = service.run_action(
                        row["entry_id"], row["action"]
                    )
                    ok = entry is not None
                else:
                    entry, missing = service.create_entry(payload.get("values", {}))
                    ok = entry is not None
                    message = (
                        f"{service.ENTITY}已登记"
                        if ok else f"缺少必填字段：{'、'.join(missing)}"
                    )
                with closing(self._connect()) as db, db:
                    if not ok:
                        db.execute(
                            "UPDATE deploy_outbox SET status=?, attempts=attempts+1, "
                            "last_error=?, updated_at=? WHERE id=?",
                            (OUTBOX_FAILED, message, now, outbox_id),
                        )
                        processed["failed"] += 1
                    else:
                        db.execute(
                            "UPDATE deploy_outbox SET status=?, attempts=attempts+1, "
                            "last_error=NULL, result=?, updated_at=? WHERE id=?",
                            (
                                OUTBOX_DONE,
                                json.dumps(
                                    {"ok": True, "message": message, "entry": entry},
                                    ensure_ascii=False,
                                ),
                                now,
                                outbox_id,
                            ),
                        )
                        processed["done"] += 1
            except Exception as exc:  # 业务异常落为 failed，队列继续处理后续
                with closing(self._connect()) as db, db:
                    db.execute(
                        "UPDATE deploy_outbox SET status=?, attempts=attempts+1, "
                        "last_error=?, updated_at=? WHERE id=?",
                        (OUTBOX_FAILED, str(exc), now, outbox_id),
                    )
                processed["failed"] += 1
        return processed

    def retry_outbox(self, outbox_id: int) -> dict[str, Any]:
        """把失败项重新置回排队，由主实例下一轮继续办理。"""
        with closing(self._connect()) as db, db:
            cur = db.execute(
                "UPDATE deploy_outbox SET status=?, last_error=NULL, updated_at=? "
                "WHERE id=? AND status=?",
                (OUTBOX_QUEUED, time.time(), outbox_id, OUTBOX_FAILED),
            )
            if cur.rowcount == 0:
                raise KeyError(outbox_id)
        return self.get_outbox(outbox_id)

    def discard_outbox(self, outbox_id: int) -> None:
        with closing(self._connect()) as db, db:
            cur = db.execute(
                "UPDATE deploy_outbox SET status=?, updated_at=? WHERE id=?",
                (OUTBOX_DISCARDED, time.time(), outbox_id),
            )
            if cur.rowcount == 0:
                raise KeyError(outbox_id)


coordinator = DeploymentCoordinator()
