#!/usr/bin/env python3
"""把既有容器/旧路径里的工作台 SQLite 迁移到持久卷位置。

背景：旧 Compose 部署没有固定数据卷，重建容器会在镜像内新建 runtime/ 目录，
重新写入示例数据，农技交接、季末计划、真实签收等既有数据随之“消失”。
本脚本把旧库文件搬到 WORKBENCH_DB（Compose 下为 /srv/data/workbench.sqlite3），
迁移后新容器挂载命名卷即可读到真实数据，记录原编号完全不变。

用法（在 backend 目录或挂载了数据卷的临时容器里执行）：
    python scripts/migrate_sqlite_volume.py \
        --source /srv/app/runtime/workbench.sqlite3 \
        --target "$WORKBENCH_DB"

安全策略：
* 默认不覆盖目标；目标已存在且记录比源库更新时拒绝迁移，需显式 --force。
* 迁移前自动备份目标库到同目录 *.before-migrate。
* 同时把源库同目录下的 WAL/SHM 辅助文件一并复制，避免丢失最近写入。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path


def module_count(db_path: Path) -> tuple[int, int]:
    """返回（模块行数之和, 非示例记录数）用于判断库的新旧。"""
    with sqlite3.connect(db_path) as db:
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "modules" not in tables:
            return 0, 0
        total = 0
        non_seed = 0
        for (encoded,) in db.execute("SELECT records FROM modules"):
            rows = json.loads(encoded)
            total += len(rows)
            non_seed += sum(
                1 for r in rows if not str(r.get("备注说明", "")).endswith("样例" + str(r.get("id", ""))[-1:])
            )
        return total, non_seed


def copy_with_wal(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    for suffix in ("-wal", "-shm"):
        side = source.with_name(source.name + suffix)
        if side.exists():
            shutil.copy2(side, target.with_name(target.name + suffix))


def main() -> int:
    parser = argparse.ArgumentParser(description="迁移工作台 SQLite 到持久卷")
    parser.add_argument("--source", required=True, type=Path, help="旧 SQLite 文件路径")
    parser.add_argument("--target", required=True, type=Path, help="持久卷内目标路径（通常取 $WORKBENCH_DB）")
    parser.add_argument("--force", action="store_true", help="目标已存在且更新时仍强制覆盖（先备份）")
    args = parser.parse_args()

    if not args.source.exists():
        print(f"[迁移] 源库不存在：{args.source}", file=sys.stderr)
        return 2

    if args.target.exists():
        src_total, src_real = module_count(args.source)
        dst_total, dst_real = module_count(args.target)
        print(f"[迁移] 目标已存在：源记录 {src_total} 条（真实 {src_real}），"
              f"目标记录 {dst_total} 条（真实 {dst_real}）")
        if dst_total >= src_total and not args.force:
            print("[迁移] 目标库不旧于源库，拒绝覆盖。如确认要用源库替换，请加 --force。", file=sys.stderr)
            return 1
        backup = args.target.with_suffix(args.target.suffix + ".before-migrate")
        shutil.copy2(args.target, backup)
        print(f"[迁移] 已备份原目标库 → {backup}")

    copy_with_wal(args.source, args.target)
    total, real = module_count(args.target)
    print(f"[迁移] 完成：{args.source} → {args.target}")
    print(f"[迁移] 校验：模块记录合计 {total} 条，其中真实业务记录 {real} 条")
    print("[迁移] 后续：确保 Compose 的 WORKBENCH_DB 指向该路径且 workbench-data 卷挂载到其父目录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
