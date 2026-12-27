# 青河流域洪水预报系统（二期）

版本：1.2.0（课程个人项目源码版）。基于一期新安江模型，提供数据入库与质控、一键及定时起报、过程线与结果查询、参数方案管理、审核签发、运行追溯、河道出流滚动校正、教学预警消息及降雨情景集合预报。使用课程模拟观测数据。

## 二期课程交付

这是青河流域洪水预报系统的公共源码仓库。课程最新总结报告、需求、架构、运维和测试证据随独立文档包提交。

报告第 8.2 节引用的源码基准为 [`98f9ec6ed8ee`](https://github.com/pophip3/qinghe-flood-forecast/commit/98f9ec6ed8eebe3a2558f6849258aa808860abb2)。[GitHub Actions 第 2 次验收](https://github.com/pophip3/qinghe-flood-forecast/actions/runs/52037534834)的 Python 3.11、3.13、Docker Compose/HTTP 和 Chromium 四项作业全部通过。

## 快速启动

安装 Git 和 Docker Desktop（或 Docker Engine 与 Compose）后，克隆并启动：

```bash
git clone https://github.com/pophip3/qinghe-flood-forecast.git
cd qinghe-flood-forecast
docker compose up -d --build --wait
```

访问 http://127.0.0.1:8000。Compose 只映射本机端口，数据库保存在 `runtime/`。个人目标电脑 Docker 部署仍待实测。

```bash
docker compose ps
python scripts/http_smoke.py http://127.0.0.1:8000
docker compose down
```

不用 Docker 时，推荐 Python 3.12（本机实测），3.11/3.13 为 CI 验证目标，运行：

```bash
python -m pip install -r requirements.txt
# 终端 A
python -m uvicorn app.model_api:app --host 127.0.0.1 --port 8001
# 终端 B（Linux/macOS）
QINGHE_MODEL_URL=http://127.0.0.1:8001 python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Windows PowerShell 的终端 B 执行：

```powershell
$env:QINGHE_MODEL_URL = "http://127.0.0.1:8001"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

业务服务需配置 `QINGHE_MODEL_URL` 才会调用独立模型服务。

首次启动自动导入四场教学数据和一期冻结方案。默认本地演示账号如下：

| 账号 | 密码 | 权限 |
|---|---|---|
| forecaster | QH-forecaster-2026 | 导入、起报、定时任务、提交审核、校正与集合 |
| reviewer | QH-reviewer-2026 | 审核签发、退回 |
| admin | QH-admin-2026 | 参数新增、归档、切换及上述管理操作（不能审核自己计算或提交的记录） |
| viewer | QH-viewer-2026 | 查询、下载、快照验证，不修改业务状态 |

## 演示流程

1. 预报员登录，上传 `events/event1.csv`，创建新数据版本；上传 `tests/data/event1_缺测.csv`，查看拒绝原因和留存的原始文件。
2. 在「起报与结果」选择 `event4 v1` 和一期冻结方案，运行模型；查看观测—模拟曲线、DC、RMSE、峰值误差和水量平衡。
3. 点击提交审核；退出后以审核员登录，打开该待审记录，填写说明，审核签发；只有已签发结果能导出 CSV 或 JSON 产品。
4. 管理员新建参数版本、比较差异、切换方案或归档非生效版本。已归档方案不参与新起报，但历史记录不受影响。
5. 打开历史预报，下载输入及参数快照、重新计算，验证哈希、流量、指标及守恒记录一致。
6. 预报员创建 1 分钟定时任务。任务固定数据和参数版本，服务器每 15 秒检查到期任务；演示完成后停用。
7. 打开「预警消息」，查看 event4 的关注级别、首次超阈时段和所用阈值版本，标记已读。管理员可修改阈值；修改只影响后续起报。登录中的工作台每 10 秒轮询站内消息。
8. 打开「集合预报」，选择刚生成的 event4 基础预报，使用 20 个成员、±20% 降雨倍率扰动和 seed=47 执行集合计算，查看 P05/P50/P95 经验分位数和基础过程线，复算并下载 JSON。

9. 打开「滚动校正」，选择 event4 基础预报，输入 12 个已到达时段、增益 0.5，建立记录。保留当前记录，留空观测输入并点击接收下一时段，形成 13 时段的新版本；也可以手动输入下一时段非负观测。复算校正快照并下载 JSON。

10. 在历史预报点击「误差分析 CSV」导出逐时段误差；此分析不等于签发产品。
11. 管理员在「模型发布」登记绑定独立参数版本的候选发布，设置灰度比例；在起报界面选默认发布规则后起报，检查模型与参数版本及审计，回滚为稳定发布后重算。显式参数和定时任务走固定版本。
12. 在「质量巡检」查看定时扫描与站内值班组告警，审核员确认；配置可选 CSV 目录、模拟坏文件并验证日报。生产短信/群消息未接入。

## 选做范围

O1 已实现按观测到达顺序修正马斯京根河道出流状态、继续预测与快照回放；O2 已实现阈值自动判定、规则版本与站内消息；O3 已实现并发情景正演、经验分位数区间与可复算结果；O4 工作台已接入上述业务。O1 使用教学历史观测回放或手动输入，未来降雨沿用已冻结情景，未接入真实观测站；O2 的 HTTP 通知已用本地接收端验证，实际值班群尚未接入。默认 400、800 m³/s 是自定教学阈值，不是官方警戒标准；集合区间并非真实洪水概率置信区间。

## 测试与接口

推荐先执行一键本机验收（独立临时数据库，不污染日常数据）：

```bash
python scripts/acceptance.py --output acceptance.json
```

1.2.0 实际通过 86/86 pytest、双进程 HTTP、四场黄金回归、灰度回滚、自动巡检、真实浏览器和备份恢复；通知三类消息已在本机 HTTP 接收端通过签名、重试、产品一致性检查。本机验收记录和课程报告另行提交，不在本仓库公开；可通过上述命令重新生成验收证据。数据库维护命令见 `python scripts/db_maintenance.py --help`。

```bash
python -m pytest tests -q
python scripts/export_openapi.py --check
```

服务已运行时可以执行真实 HTTP 集成检查（会创建并签发一条演示记录）：

```bash
python scripts/http_smoke.py http://127.0.0.1:8000
```

浏览器实操脚本：`python -m pip install playwright==1.57.0`、`python -m playwright install chromium`、`python scripts/browser_smoke.py`。本版真实 Chromium、Playwright 已在本机完成实操；CI 已配置对应任务；浏览器任务固定 Ubuntu 24.04 以兼容 Playwright 1.57.0。实际远程测试结果以仓库 Actions 记录为准。

接口定义：`contracts/openapi.json`、`contracts/model-openapi.json`（模型服务），运行时 `/openapi.json`；交互 API 文档为 `/docs`（Swagger UI 默认需要加载在线静态资源）。系统工作台自身无需外部 CDN。

## 项目结构

```text
app/                  FastAPI、SQLite、认证、质控、预报服务、选做扩展、网页
qinghe_xaj/           一期核心模型（未改动）
events/               四场洪水原始数据
params_*.csv          初值、DE 基线、冻结率定参数和多起点参数
basin_info.csv        流域与站点参数
events_index.csv      洪水时段与初始状态
calibrate.py          一期 DE 率定
hybrid_calibrate.py   一期 DE+TRF 率定
run_project.py        一期评价与守恒核算
run.py                一期离线复算入口
golden/               一期冻结指标的回归基准
tests/                模型、数据、接口与业务测试
scripts/              OpenAPI、HTTP、浏览器、一键验收及数据库维护
contracts/            机器可读 OpenAPI 接口契约（CI 校验基准）
Dockerfile            镜像构建
compose.yaml          服务部署
.github/workflows/    自动测试、Compose/HTTP 与浏览器检查配置
runtime/              本地数据库目录（交付不包含运行数据库）
```

## 账号与版本说明

可在首次初始化前通过 `QINGHE_ADMIN_PASSWORD`、`QINGHE_FORECASTER_PASSWORD`、`QINGHE_REVIEWER_PASSWORD`、`QINGHE_VIEWER_PASSWORD` 环境变量设置自定义密码（至少 10 字符）。已有账号不会因环境变量变化自动重置。课堂默认账号仅用于本地演示，不将服务直接暴露到公网。

公共仓库的课程源码历史从 1.2.0 快照开始。课程总结报告表 8-1 记录了此前的本地开发历史。源码及验收所需数据、接口契约和 CI 配置可从此仓库获取。

## 1.2.0 交付补充

- 签发事务生成签发产品和超阈预警通知，自动巡检生成质量告警；默认仅入持久化队列，不向外发送。设置 `QINGHE_NOTIFICATION_URL` 后由后台 HTTP POST 投递，接收端须按 Idempotency-Key 去重，可选 `QINGHE_NOTIFICATION_SECRET` 校验签名。
- 审核员/管理员在质量巡检页查看投递状态及六站 CSV 到报统计；默认站内消息即时可查，对外产品必须签发。
- 本机验收：`python scripts/acceptance.py --output acceptance.json`。独立浏览器：`python scripts/browser_smoke.py`（需要 Chromium）；可通过命令重新生成实操证据。
- 远程仓库为个人源码版，课程提交文档另行提交。本机标签 v1.2.0-local 不代替课程最终验收标签。实际值班群、实时站网和生产运行指标未验证。
