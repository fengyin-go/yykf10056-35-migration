"""Durable module records; a write transaction holds its snapshot through validation.

数据落在 WORKBENCH_DB 指向的 SQLite 文件中（Compose 部署位于命名卷内），
容器重建后重新打开同一文件即可恢复全部业务记录与原编号。

写入前先过部署闸门（app.deployment）：只有当前在共享库中持有主实例租约的
节点才能写，备用实例一律拒绝，保证切换期间同一时刻只有一个后端实际接收写入。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import sqlite3

from app.config import settings
from app.seed import SEED_ROWS


class WriteRejectedError(Exception):
    """备用实例收到写请求时抛出，路由层据此返回 503 并带出当前主实例地址。"""

    def __init__(self, role: str, active: dict | None):
        self.role = role
        self.active = active
        if active and active.get("base_url"):
            detail = (
                f"本实例当前角色为{role}，不可写入；"
                f"请改由主实例 {active['base_url']} 办理（节点 {active.get('node_name')}）"
            )
        else:
            detail = "当前没有可用的主实例，写入暂不可用，请稍后重试或等待切换完成"
        super().__init__(detail)


class Store:
    def __init__(self):
        self.path = Path(settings.db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        # 部署闸门：由 app.deployment 在启动时注入，返回当前节点角色与主实例信息。
        self.gate = None
        with closing(self.connect()) as db, db:
            self._apply_pragmas(db)
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        self._apply_pragmas(db)
        return db

    @staticmethod
    def _apply_pragmas(db: sqlite3.Connection) -> None:
        # WAL 允许多个实例并发读取、单个实例写入，配合 busy_timeout 平滑等待锁，
        # 是多容器共享同一 SQLite 文件的基础设置。
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA synchronous=NORMAL")

    def require_writable(self) -> None:
        """写入闸门：仅主实例放行。gate 未安装时（测试/早期启动）默认放行。"""
        if self.gate is None:
            return
        role, active = self.gate()
        if role != "active":
            raise WriteRejectedError(role, active)

    @contextmanager
    def edit(self, module):
        self.require_writable()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
