# 手工展台补位预测

微桥手作周市的展商候补岗的纯后端工作流。候补名额按展商确认间隔和此前摆摊记录调整。全量电话确认容易占满开市前的排班，靠固定天数会漏掉尚未确认且需搬运的摊位。把候补叫号概率、保留时段与需要人工核实的展台交接给排位岗。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            手工展台补位预测的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现Probit 二元分类
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询和结果审核接口
│   │   ├── schemas/           校验数据集和计算任务的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18279/healthz
curl --fail http://127.0.0.1:18279/api/workflow
```

直接访问 API 使用端口 19279，通过网关使用 18279，PostgreSQL 映射至 17779。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `craft-standby-s14.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-craft-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/maker-booth-history` 定位 `craft-standby-s14.csv`。自有批次通过 `POST /api/maker-booth-history` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 Probit 二元分类 指标 `holdout_auc`。门槛为 ≥ 0.81，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18279/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-craft-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/stand-backfill-roster` 发布手工展台补位预测的交接结果，主字段为 `standby_probability`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。
按 `queue` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。各组同时汇总 `hold_unload_minutes`。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 卸货班临时保留档候补名单

卸货班使用 90 分钟、最多 6 人的临时保留档。候补名单不另开入口，仍由上面的 `stand-backfill-roster` 原入口承载：响应在既有分页与分组视图之外新增 `roster` 块，核心规则在 `backend/src/domain/roster.py`（纯标准库，可脱离数据库直接测试）。

- **排序以原始把握为准**：按发布产物的 `standby_probability` 原始连续值降序（同值按 `id` 升序）。工作单上的阈值化展示位（是否叫号的 1/0）不参与排序，也不会把两人不同的把握压成相同值。回读每位入选人的 `confidence` / `standby_probability` 均为入选当时的原始值。
- **容量硬约束**：每人占用按工作单卸货分钟计（优先取源观测的 `unload_minutes`，发布产物未带时回退 `hold_unload_minutes`）；贪心按把握顺序装入，`reserved_minutes ≤ 90` 且 `member_count ≤ 6`。装不下的高位候选进入 `waitlist` 并给出原因（`remaining_minutes`、`headcount_full`、`exceeds_block_minutes` 等），后面更短的候选仍会尝试填入余量。
- **回读字段**：`roster.members`（含 `id`、`position`、`confidence`、`minutes`/`reserved_minutes`、`origin`）、`selected_ids`、`reserved_minutes`、`remaining_minutes`、`member_count`、`remaining_slots`，以及 `remaining = {"minutes", "people"}`。
- **发出即冻结**：`POST /api/runs/{id}/release/stand-backfill-roster`（或同前缀 `/issue`）按当前发布产物生成并持久化冻结快照（迁移 `003_unload_rosters.sql` 的 `unload_rosters` 表）。重复调用是重试，返回同一份已发名单，**不换已发人**；重算产生的新运行属于新 `run_id`，不影响本单。
- **晚到记录只进未占用时段**：`POST /api/runs/{id}/release/stand-backfill-roster/late`，请求体 `{"records": [{...工作单...}]}`（也接受 `late_records` / `rows` 键）。晚到记录按原始把握排序后只填入发出后剩余的分钟与名额；任何晚到记录都不替换、不改写已发人，同 `id` 的迟到/重试（即使把握或分钟已变）只登记忽略。装不进余量的晚到候选进入 `late_waitlist`。
- **回读核对**：`GET /api/runs/{id}/release/stand-backfill-roster/readback` 返回冻结名单、晚到准入、每人原始把握与保留分钟、合计与剩余及事件流水。名单发出前调用晚到接口返回 `409 roster_not_issued`；运行未审批返回 `409 release_not_approved`。
- **性能**：180 条观测、30 条待叫（`fixture.sample_rows()` 的固定规模）下，从已评分的 30 条记录生成回读在本机毫秒级完成，接口端到端（含一次数据库读取）远低于 3 秒预算。

本地在 `backend/` 执行 `python -m pytest -q tests` 运行测试；`src/domain/roster.py` 的规则测试不依赖 PostgreSQL 与 Redis。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `confirmation_age_days` | 0–45 |
| `past_occupancy` | 0–1 |
| `unload_minutes` | 0–150 |
| `needs_standby` | 0–1 |
| `observed` | 0–1 |

调优字段为 `notify_probability`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛、样本和卸货班候补名单规则（`roster.py`：90 分钟/6 人选型、发出冻结、晚到准入与回读）。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
