#!/usr/bin/env python3
"""工作台滚动切换端到端演练（自包含，仅用标准库）。

在同一持久 SQLite 上启动两个后端实例（旧入口 A / 新入口 B，各自独立身份文件），
通过真实 HTTP 请求验证：

  1. 持久卷：数据与原编号在实例重建后仍可恢复；三张旧农技交接按旧 ID 可查。
  2. 单写入者：任意时刻只有主实例（active）真正落库，备用实例写请求只排队。
  3. 排队不等于已办：备用实例收到的提交不改变业务行，不被当作已签收/已发布。
  4. 真实已签才可发布：季末计划发布经核验联读取 change 表，草稿/待确认/排队均拦截。
  5. 一笔已签真实变更在任意可用实例上都能被季末发布读取到。
  6. S7 滚动场景：签收打到新容器 → 中断切换并凭令牌恢复 → 发布并查旧交接，
     能明确何时仍须等切换、原变更是否已生效。
  7. 凭据追查：排队件失败后可用原编号追查位置并重投，业务继续。
  8. TTL 故障转移：主实例停机后备用实例在 TTL 内接管，全程无分脑。

用法：
    python scripts/rolling_cutover_demo.py
退出码 0 表示全部验收点通过。
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "demo-deploy-token"
PORT_A = 18010
PORT_B = 18011
TTL = 6
URL_A = f"http://127.0.0.1:{PORT_A}"
URL_B = f"http://127.0.0.1:{PORT_B}"

results: list[tuple[bool, str]] = []


def check(cond: bool, label: str) -> None:
    results.append((bool(cond), label))
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")


def http(method: str, url: str, body: dict | None = None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Deploy-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def wait_health(url: str, timeout: float = 20) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status, _ = http("GET", f"{url}/api/health")
            if status == 200:
                return
        except Exception:
            pass
        time.sleep(0.4)
    raise RuntimeError(f"节点未在 {timeout}s 内就绪：{url}")


def wait_role(url: str, role: str, timeout: float = None) -> dict:
    timeout = timeout or TTL + 8
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        _, last = http("GET", f"{url}/api/deployment/status")
        if last.get("role") == role:
            return last
        time.sleep(0.5)
    raise AssertionError(f"{url} 未在超时内变成 {role}，最后状态：{last}")


def start_node(port: int, name: str, identity: Path, db: Path) -> subprocess.Popen:
    env = dict(os.environ)
    env.update(
        {
            "WORKBENCH_DB": str(db),
            "WORKBENCH_IDENTITY_FILE": str(identity),
            "WORKBENCH_NODE_URL": f"http://127.0.0.1:{port}",
            "WORKBENCH_NODE_NAME": name,
            "WORKBENCH_DEPLOY_TOKEN": TOKEN,
            "WORKBENCH_NODE_TTL": str(TTL),
            "WORKBENCH_HEARTBEAT_SECONDS": "1",
        }
    )
    log = open(identity.parent / f"{name}.log", "w")
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
    )


def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="workbench-cutover-"))
    db = workdir / "data" / "workbench.sqlite3"
    ida = workdir / "ida" / "node.identity"
    idb = workdir / "idb" / "node.identity"
    for p in (db.parent, ida.parent, idb.parent):
        p.mkdir(parents=True, exist_ok=True)

    procs: list[subprocess.Popen] = []
    try:
        # ---- 启动旧入口 A，它先成为主实例 ----
        procs.append(start_node(PORT_A, "node-a", ida, db))
        wait_health(URL_A)
        wait_role(URL_A, "active")
        check(True, "旧入口 A 启动后成为唯一主实例")

        # ---- 三张旧农技交接（种子 HAND-0001..0003）按旧 ID 可查 ----
        for hid in (1, 2, 3):
            st, row = http("GET", f"{URL_A}/api/handover/{hid}")
            check(st == 200 and row["登记编号"] == f"HAND-{hid:04d}",
                  f"旧农技交接 id={hid} 按原编号可查（{row.get('登记编号')}）")

        # ---- 新入口 B 启动，成为备用实例，共享同一数据库 ----
        procs.append(start_node(PORT_B, "node-b", idb, db))
        wait_health(URL_B)
        wait_role(URL_B, "standby")
        check(True, "新入口 B 启动后为备用实例，与 A 共享同一数据库")

        # ---- 单写入者：B 上写只排队，业务行不变 ----
        st, resp = http("POST", f"{URL_B}/api/handover",
                        {"values": {"交出人员": "王农技", "接班农技": "李农技", "遗留事项": "滚动期提交"}})
        check(st == 202 and resp.get("queued"), "备用实例 B 的登记返回 202 并进入排队")
        _, page = http("GET", f"{URL_B}/api/handover?size=200")
        check(page["total"] == 3, "排队未落库：交接仍只有 3 条，提交不被当作已办")

        # ---- S7：旧入口建变更与同版本季末计划 ----
        http("POST", f"{URL_A}/api/change",
             {"values": {"变更事项": "S7 轮作", "影响田块": "FIEL-0001",
                         "生效日期": "2026-12-12", "生效版本": "S7"}})
        http("POST", f"{URL_A}/api/seasonplan",
             {"values": {"季度名称": "2026 冬末", "耕种方案": "p", "植保方案": "q", "生效版本": "S7"}})
        cid = next(r["id"] for r in http("GET", f"{URL_A}/api/change?size=200")[1]["items"]
                   if r.get("生效版本") == "S7")
        pid = next(r["id"] for r in http("GET", f"{URL_A}/api/seasonplan?size=200")[1]["items"]
                   if r.get("生效版本") == "S7")

        # ---- 未真实签收不可发布（草稿、待确认都拦）----
        st, resp = http("POST", f"{URL_A}/api/seasonplan/{pid}/actions", {"action": "发布计划"})
        check(st == 200 and resp["ok"] is False, "草稿变更未签收时，季末发布被核验联拦截")
        http("POST", f"{URL_A}/api/change/{cid}/actions", {"action": "提交确认"})
        st, resp = http("POST", f"{URL_A}/api/seasonplan/{pid}/actions", {"action": "发布计划"})
        check(resp["ok"] is False, "待确认变更仍未真实签收，发布继续被拦截")

        # ---- S7 签收请求在滚动中被导向新容器 B（网络没回）：只排队 ----
        st, resp = http("POST", f"{URL_B}/api/change/{cid}/actions", {"action": "签收变更"})
        qid_sign = resp["queued"]["id"]
        check(st == 202, "S7 签收打到备用实例 B：受理排队但不虚假签收")
        _, change = http("GET", f"{URL_A}/api/change/{cid}")
        check(change["status"] == "待确认", "切换未完成时 S7 仍待确认，原变更尚未生效")

        # ---- 部署方中断一次切换并恢复：凭令牌把 B 接管为唯一主实例 ----
        st, resp = http("POST", f"{URL_B}/api/deployment/takeover", token=TOKEN)
        check(st == 200 and resp["role"] == "active", "凭部署令牌在 B 执行接管，中断切换并恢复")
        st, bad = http("POST", f"{URL_A}/api/deployment/takeover", token="wrong")
        check(st == 401, "错误令牌的接管被拒绝")
        time.sleep(2)
        _, nodes = http("GET", f"{URL_B}/api/deployment/nodes")
        active_nodes = [n for n in nodes["nodes"] if n["role"] == "active"]
        check(len(active_nodes) == 1 and active_nodes[0]["node_name"] == "node-b",
              "接管后全程只有一个有写入资格的主实例（无分脑）")

        # ---- B 成为主实例后消化排队：先签收 S7 ----
        deadline = time.time() + 8
        while time.time() < deadline:
            item = http("GET", f"{URL_B}/api/deployment/outbox/{qid_sign}")[1]
            if item["status"] == "done":
                break
            time.sleep(0.5)
        _, change = http("GET", f"{URL_B}/api/change/{cid}")
        check(item["status"] == "done" and change["status"] == "已确认",
              "原 S7 变更已真实生效（已确认），排队签收由主实例办理完成")

        # ---- 从可用页面（B）办 S7 发布：能读到真实已签，放行 ----
        st, resp = http("POST", f"{URL_B}/api/seasonplan/{pid}/actions", {"action": "发布计划"})
        check(resp["ok"] and resp["entry"]["status"] == "已确认",
              "读到真实已签后 S7 季末计划发布成功")
        # 在另一个实例 A 上也能读到这笔已发布（共享数据库，任意可用实例可见）
        _, plan_on_a = http("GET", f"{URL_A}/api/seasonplan/{pid}")
        check(plan_on_a["status"] == "已确认", "已发布计划在任意可用实例上都能读取到")
        _, old = http("GET", f"{URL_A}/api/handover/2")
        check(old["登记编号"] == "HAND-0002", "发布后查旧交接，原编号与在场记录仍在")

        # ---- 凭据追查：制造一个失败排队件再重投（此时 B 为主实例，A 为备用）----
        http("POST", f"{URL_B}/api/change",
             {"values": {"变更事项": "S8", "影响田块": "FIEL-0002",
                         "生效日期": "2026-12-12", "生效版本": "S8"}})
        http("POST", f"{URL_B}/api/seasonplan",
             {"values": {"季度名称": "S8 季", "耕种方案": "p", "植保方案": "q", "生效版本": "S8"}})
        cid8 = next(r["id"] for r in http("GET", f"{URL_B}/api/change?size=200")[1]["items"]
                    if r.get("生效版本") == "S8")
        pid8 = next(r["id"] for r in http("GET", f"{URL_B}/api/seasonplan?size=200")[1]["items"]
                    if r.get("生效版本") == "S8")
        # 在备用入口 A 排队一个必然失败的发布（S8 变更尚未签收）
        _, q = http("POST", f"{URL_A}/api/seasonplan/{pid8}/actions", {"action": "发布计划"})
        qid8 = q["queued"]["id"]
        deadline = time.time() + 8
        while time.time() < deadline:
            item = http("GET", f"{URL_B}/api/deployment/outbox/{qid8}")[1]
            if item["status"] != "queued":
                break
            time.sleep(0.5)
        check(item["status"] == "failed", "未签收先发布的排队件落为 failed，业务行未被误发布")
        # 真实签收后用原凭据重投
        http("POST", f"{URL_B}/api/change/{cid8}/actions", {"action": "签收变更"})
        st, _ = http("POST", f"{URL_B}/api/deployment/outbox/{qid8}/retry", token=TOKEN)
        check(st == 200, "凭原办理凭据（排队编号）重投失败件")
        deadline = time.time() + 8
        while time.time() < deadline:
            item = http("GET", f"{URL_B}/api/deployment/outbox/{qid8}")[1]
            if item["status"] == "done":
                break
            time.sleep(0.5)
        _, plan8 = http("GET", f"{URL_B}/api/seasonplan/{pid8}")
        check(item["status"] == "done" and plan8["status"] == "已确认",
              "重投后业务继续，S8 计划成功发布")

        # ---- TTL 故障转移：停掉主实例 B，A 在 TTL 内接管，无分脑 ----
        b_proc = procs[1]
        b_proc.terminate()
        b_proc.wait(timeout=10)
        try:
            http("GET", f"{URL_B}/api/health")
            b_still = True
        except Exception:
            b_still = False
        check(not b_still, "主实例 B 已停机")
        status_a = wait_role(URL_A, "active", timeout=TTL + 8)
        check(status_a["writable"] is True, f"A 在 TTL({TTL}s) 后自动接管为主实例并可写")
        st, note = http("POST", f"{URL_A}/api/note",
                        {"values": {"记录日期": "2026-12-12", "田块编号": "FIEL-0001", "观察内容": "接管后写入"}})
        check(st == 200 and note.get("entry") and note.get("queued") is None,
              "接管后 A 直接接收写入（不再排队）")

        # ---- 容器重建：用同一数据库/身份重新拉起 B，数据按原编号恢复 ----
        procs[1] = start_node(PORT_B, "node-b", idb, db)
        wait_health(URL_B)
        _, restored = http("GET", f"{URL_B}/api/change/{cid}")
        check(restored["id"] == cid and restored["生效版本"] == "S7" and restored["status"] == "已确认",
              "容器停机重建挂回数据卷后，S7 变更按原编号恢复且状态保持")
        for hid in (1, 2, 3):
            st, row = http("GET", f"{URL_B}/api/handover/{hid}")
            check(st == 200 and row["登记编号"] == f"HAND-{hid:04d}",
                  f"重建后旧农技交接 id={hid} 仍按旧 ID 查询")

    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
        for proc in procs:
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        shutil.rmtree(workdir, ignore_errors=True)

    passed = sum(1 for ok, _ in results if ok)
    print(f"\n==== 演练结果：{passed}/{len(results)} 通过 ====")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
