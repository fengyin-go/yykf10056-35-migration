# 农田托管调度台

农技员编排托管田块、分配农机与作业时序，各方签收农事后按统一作业计划执行。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/DeploymentBanner.vue   部署核验联状态条（主备/办理地址/排队）
│   ├── src/api/deployment.ts            核验联与排队追查 API
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py    通用查询/导出/登记/动作接口
│   ├── app/routers/deployment.py  部署核验联：角色/接管/排队追查
│   ├── app/deployment.py      主备选举、写入闸门、排队 Outbox
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架（含发布核验）
│   ├── app/store.py          SQLite 持久仓库（写入前过主实例闸门）
│   ├── app/config.py         持久卷/节点/令牌等环境配置
│   └── scripts/              数据卷迁移与滚动切换演练脚本
├── .env.example
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 田块登记 | `field` | 田块 | 田块编号、面积亩、土壤类型 |
| 农时编排 | `season` | 农时 | 农时名称、起止日期、作物类型 |
| 农机调度 | `machine` | 农机 | 农机编号、农机类型、驾驶员 |
| 作业通知 | `task` | 作业单 | 作业日期、作业类型、田块编号 |
| 耕耘记录 | `tillage` | 耕耘记录 | 作业日期、耕地深度、旋耕次数 |
| 播种记录 | `seed` | 播种记录 | 播种日期、种子品种、播种量斤 |
| 灌溉安排 | `irrigate` | 灌溉安排 | 灌溉日期、灌溉方式、水量方 |
| 施肥记录 | `fertilize` | 施肥记录 | 施肥日期、肥料种类、用量公斤 |
| 植保记录 | `pesticide` | 植保记录 | 施药日期、药剂名称、用量毫升 |
| 收获安排 | `harvest` | 收获安排 | 收获日期、预计产量、收割方式 |
| 烘干批次 | `drying` | 烘干批次 | 批次编号、进粮日期、水分率 |
| 仓储记录 | `storage` | 仓储记录 | 入库日期、仓号柜号、入库重量 |
| 品质检测 | `quality` | 品质检测 | 检测日期、样本编号、检测项目 |
| 变更签收 | `change` | 变更单 | 变更事项、影响田块、生效日期 |
| 田管进度 | `progress` | 田管进度 | 田块编号、当前阶段、完成率 |
| 农事笔记 | `note` | 农事笔记 | 记录日期、田块编号、观察内容 |
| 农技交接 | `handover` | 交接单 | 交出人员、接班农技、遗留事项 |
| 季末计划 | `seasonplan` | 季末计划 | 季度名称、耕种方案、植保方案 |
| 产量记录 | `cropyield` | 产量记录 | 田块编号、实收产量、亩产公斤 |
| 测土配方 | `soil` | 测土配方 | 采样日期、氮含量、磷含量 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 持久卷与滚动切换

### 数据持久化

- SQLite 文件由 `WORKBENCH_DB` 指定。Compose 部署把命名卷 `workbench-data`
  挂到 `/srv/data`，数据库写在卷内；**容器停机/重建后重新挂回同一卷，
  农技交接、季末计划、真实签收等数据按原编号完整恢复，不会再读到新建示例数据**。
- 每个实例另有独立身份卷（`workbench-identity*`，路径由 `WORKBENCH_IDENTITY_FILE`
  指定），重建容器身份不变；数据库卷共享、身份卷各自独立。
- 旧部署（数据写在镜像内 `runtime/`）先用迁移脚本搬到卷内，再启动新部署：

```bash
# 在挂了数据卷的临时容器或宿主机上执行
python scripts/migrate_sqlite_volume.py \
  --source /srv/app/runtime/workbench.sqlite3 \
  --target /srv/data/workbench.sqlite3
# 目标已存在且不旧时默认拒绝覆盖；确认替换加 --force（会先备份 .before-migrate）
```

### 单写入者选举与写入闸门

- 多个后端实例共享同一 SQLite，在库内 `deploy_nodes` 表用心跳租约选举：
  同一时刻只有一个 `active`（主实例），其余为 `standby`；心跳超过
  `WORKBENCH_NODE_TTL`（默认 20s）判失活，备用实例自动接管，全程无分脑。
- 每次写入先过 `store` 的写入闸门：非主实例一律不直接落库。
  备用实例收到的登记/动作返回 **HTTP 202** 并进入 `deploy_outbox` 排队，
  业务记录完全不变 —— **排队中的提交不会被当成已签收/已发布**。
- 主实例后台按编号顺序消化队列，结果回写 `queued/done/failed/discarded`。

### 部署核验联

| 接口 | 说明 |
| --- | --- |
| `GET /api/deployment/status` | 本实例角色、实际接收写入的主实例及其办理地址、排队数、数据库路径 |
| `GET /api/deployment/nodes` | 全部在线节点与心跳 |
| `GET /api/deployment/outbox[/{id}]` | 凭排队编号追查提交处在什么位置 |
| `POST /api/deployment/takeover` | 凭令牌中断切换并恢复，让本实例成为唯一主实例 |
| `POST /api/deployment/stepdown` | 主动退位 |
| `POST /api/deployment/outbox/{id}/retry` | 凭原凭据重投失败件，继续可用的真实业务 |
| `POST /api/deployment/outbox/{id}/discard` | 作废排队件 |

管理动作必须带请求头 `X-Deploy-Token: $WORKBENCH_DEPLOY_TOKEN`（见 `.env.example`）。
每个响应还带 `X-Workbench-Role`、`X-Workbench-Active-Url` 头；前端状态条据此
显示“当前为接收写入的主实例 / 仍须等切换完成”。

### 发布核验

季末计划“发布计划”只认真实已签（变更状态 `已确认`）：同版本变更处于草稿、
待确认，或其签收动作仍在 outbox 排队时，发布一律被拦截
（`app/services/seasonplan.py` 的 `ACTION_HOLD`）。一笔已签真实变更落在共享库后，
任意可用实例上的季末发布都能读到。

### 双入口滚动演练

```bash
# 自包含：起两个实例跑完全部验收点（28 项），退出码 0 即通过
make cutover-demo
# 或：docker compose --profile canary up -d backend-canary 起第二个入口
```

演练覆盖：旧入口 S7 签收在滚动中被导向新容器 → 只排队不虚签 → 凭令牌中断切换并
接管 → 主实例消化队列使原变更生效 → 从可用页面发布并查旧交接 → TTL 故障转移 →
容器重建后三张旧交接（HAND-0001~0003）按旧 ID 恢复。

### 相关环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WORKBENCH_DB` | `runtime/workbench.sqlite3` | SQLite 路径，Compose 指向 `/srv/data` |
| `WORKBENCH_IDENTITY_FILE` | 数据目录内 `node.identity` | 节点身份文件 |
| `WORKBENCH_NODE_URL` | 空 | 本实例对外办理地址，核验联返回给页面/网关 |
| `WORKBENCH_NODE_NAME` | 主机名 | 节点名 |
| `WORKBENCH_DEPLOY_TOKEN` | 空 | 核验联管理凭据，未配置则管理接口不可用 |
| `WORKBENCH_NODE_TTL` | 20 | 心跳失活秒数，超时可被接管 |
| `WORKBENCH_HEARTBEAT_SECONDS` | 5 | 心跳与队列处理间隔 |
