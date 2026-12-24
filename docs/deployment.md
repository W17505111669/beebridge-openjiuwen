# 蜂桥 BeeBridge v4.1 部署与复现指南（`docs/deployment.md`）

> **合规声明**：BeeBridge v4.1 源码按 **Apache-2.0** 开源；Dolibarr 24.0.3（**GPL-3.0**）仅以独立 Docker 官方镜像容器方式拉起并对外提供 Web 页面访问，本仓库不包含任何 GPL 代码。所有预置账户、税号、供应商名称均系合成测试夹具（Synthetic Fixtures）。

---

## 一、环境前置要求

- **操作系统**：Linux / macOS / Windows 10/11（Windows 支持原生 Docker Desktop，未安装时可选通过 `WSL_DISTRO` 环境变量调度 WSL2 内 Docker Engine）
- **容器运行时**：Docker + Docker Compose v2
- **Python 环境**：Python 3.11、3.12 或 3.13（`pyproject.toml` 已配置 `[tool.pytest.ini_options] pythonpath = ["."]`）
- **多模态与文本模型 Key（仅异常诊断与自愈阶段触发）**：在 `.env` 配置 `LLM_API_KEY`（DOM/A11y 规划）与 `VLM_API_KEY`（Canvas/SoM 视觉定位，兼容阿里云百炼 DashScope 等任意 OpenAI-Compatible 端点），`Tier-1` 常态热路径无需 Key 即可 0-Token 跑通

---

## 二、一键本地 Docker 栈拉起与控制台启动

```bash
# 1. 克隆仓库并准备环境变量（严禁提交真实 .env 至版本库）
cp .env.example .env
# 按需填写 .env 中的 LLM_API_KEY、VLM_API_KEY、OPS_CONSOLE_API_KEY、OPS_APPROVER_API_KEY、CREDENTIAL_VAULT_KEY
# 注：设置 BEEBRIDGE_ENV=production 时，将强制校验上述全部密钥及 Dolibarr/MariaDB/Expense Portal 口令不得使用开发默认值

# 2. 一键拉起基础设施容器（docker-compose.yml 已锁定 dolibarr/dolibarr:24.0.3、mariadb:10.11、redis:7-alpine）：
#    - MariaDB 10.11（空卷首次启动自动挂载 docker/mariadb-init/01_init.sql 创建 doli_erp 与 doli_treasury 并授权）
#    - Redis 7 AOF（90 天级持久化断点仓库）
#    - 双 Dolibarr 24.0.3 实例 (:8101 ERP 与 :8102 Treasury)
#    - 异构第二真实系统 Legacy Expense Portal (:8104) 与 Ops Console (:8100，内置 non-root appuser 与 requirements.lock)
docker compose up -d

# 3. 本地开发/评审模式安装锁定依赖与 Chromium
python -m venv .venv
source .venv/bin/activate          # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.lock && pip install -e . --no-deps
playwright install chromium

# 4. 启动后端服务与异构门户（本地源码调试）
uvicorn apps.ops_console.backend.api:app --host 127.0.0.1 --port 8100 --env-file .env
```

打开浏览器访问 `http://127.0.0.1:8100`，在右上角或鉴权弹窗输入 `.env` 中的 `OPS_CONSOLE_API_KEY` 即可解锁 `BeeBridge Studio v4.1`。

### 可选的网页工具网关

先启动控制台，在接入向导保存自定义网页表单，确认金额字段或选择无金额。旧配置未确认时只有接口定义。让 MCP 客户端从项目根目录启动以下子进程，本机端口以控制台实际地址为准。

```bash
python -m packages.openjiuwen_legacy_mcp.mcp_server --transport stdio --console-url http://127.0.0.1:8100
```

省略 `--console-url` 时仅有 8 个固定工具。该参数仅接受本机 HTTP 地址，`8120` 是网关自身使用 HTTP 传输时的默认端口。命令行不传递密钥。启用鉴权的环境应在应用内通过 `create_official_mcp_server(client_factory=...)` 注入每次返回已授权 `httpx.AsyncClient` 的工厂，并设置控制台的 `base_url`。授权失败或控制台不可达时会报错。

用 `list_tools` 获取最新字段。调用 `<应用ID>.submit_entry` 时把 ID 中的连字符换成下划线，提供非空 `idempotency_key` 和所需业务字段。网关会再次查询目录，已删除的工具不能提交。收到 `PENDING_APPROVAL` 时回控制台审批，收到 `UNVERIFIED` 或请求超时时先核对目标记录，避免重投。

仅在隔离的本地模拟站验证。添加 `qa-accept` 表单，设 `product` 为必填，选择无金额、文本回执和选择器 `#ok`。运行 `python tests/manual/check_profile_stdio.py --console-url http://127.0.0.1:8100 --key STDIO-QA-1`，脚本会自动启动网关并同号调用两次。检查模拟站仅保存一条记录。

---

## 三、公网在线演示部署模式（`PUBLIC_DEMO_MODE=true`）

为方便决赛评委无需配置凭证即可在线试玩，同时保护宿主资源不被刷爆：

```bash
PUBLIC_DEMO_MODE=true
DEMO_RATE_LIMIT_PER_MIN=12
MAX_CONCURRENT_BROWSERS=2
```

启用该模式后：
1. 前端自动解除强制本地 Token 阻塞（保留完整控制台读写防越权边界），顶部与抽屉展示只读公开体验护栏；
2. `public_demo_rate_limit_middleware` 对写操作执行 **每分钟每 IP `12` 次滑动窗口限流**（超限返回 `HTTP 429`）；
3. 控制抽屉提供 **「重置演示环境（Clean Reset）」**（`POST /api/demo/reset`），自动调用 `cleanup_dirty_records` 与内存事件清零，一键还原纯净双库与 `0` 脏账状态；
4. 所有 Playwright 浏览上下文均受 `MAX_CONCURRENT_BROWSERS=2` 信号量限制，`async with managed_playwright_browser()` 保障异常后 Chromium 进程 0 残留。

---

## 四、测试账夹具与自动化验证清单

| 维度 | 说明 / 命令 | 期望结果 |
| :--- | :--- | :--- |
| **合成测试夹具** | 供应商 `Alibaba-Cloud-East` / `TestVendor-Cloud`、税号 `91330100MA2800001X`、测试口令均由 `.env.example` / `CredentialVault` 运行时加密注入 | 0 真实商业隐私泄露 |
| **脏数据一键清洗** | `python scripts/cleanup_dirty_records.py` | 输出 `dual_db_posted_balanced: true` |
| **全量主仓测试** | `pytest tests/ -q` | 含分布式限流/幂等/Prometheus `/metrics`、Profile 生成器、并发护栏、Maker-Checker/SSRF、AST 架构门禁、双异构门户与合规测试 100% 通过 |
| **静态质量门禁** | `ruff check .` & `mypy` | 0 Lint 错误、0 反向导入、0 静默 `except: pass` |
| **Profile 自动生成** | `beebridge profile-init --url "http://127.0.0.1:8104/expense/submit.html" --login-url "http://127.0.0.1:8104/login"` | Playwright 自动提取 DOM 多信号并输出合法 `TargetSystemProfile` JSON |
| **Prometheus 观测指标** | `curl -s http://127.0.0.1:8100/metrics` | 返回 200 及 `beebridge_requests_total`、`beebridge_request_duration_seconds`、`beebridge_browser_pool_active`、`beebridge_self_heal_total`、`beebridge_hitl_approvals_total` |
| **Windows 桌面 / 零配置自发现** | `python scripts/demo_desktop_bridge.py` & `python scripts/demo_systemview_e2e.py` | 验证 Win32 `LegacySim 2004` GDI 漂移 3/3 自愈（`08_desktop_sim_drift_som.png`）与本机 `SystemView 5.0` 6 阶段调参/HITL/仿真对比（`09_systemview_live_e2e.png`）；零配置全自动执行可调 `beebridge desktop-auto` 或 `POST /api/desktop/auto-run` |
| **生态资产测试** | `pytest ecosystem_assets/ -q` | 4 个独立开源资产全部 100% 通过且 0 Dolibarr 耦合 |
| **长稳并发压测** | `python scripts/soak_test_30min.py --duration-minutes 30 --concurrency 2` | `1,082` 请求 `0` 错误、`0` 残余 Chromium、MariaDB 全表对称 |

---

## 五、常见问题排查（Troubleshooting）

1. **Docker 容器未响应或 `01_init.sql` 未执行**：仅当 MariaDB 数据卷为空卷时触发 `/docker-entrypoint-initdb.d/`；如曾失败初始化，可先执行 `docker compose down -v && docker compose up -d`。
2. **Windows 本机未装 Docker Desktop**：在 `.env` 中设置 `WSL_DISTRO=Ubuntu-22.04`（或实际发行版名称），`dolibarr_adapter.py` 将按平台安全降级调度 WSL Docker；Linux / macOS 则直接调用本机 `docker` CLI。
3. **Playwright 缺浏览器二进制**：运行 `playwright install chromium`（Linux 容器内 `Dockerfile` 已内置 `playwright install --with-deps chromium`）。
4. **Redis 未就绪导致断点测试失败**：确认 `:6379` Redis 7 AOF 正在运行；`PersistentInterruptCheckpointer` 提供 AOF 状态检查与显式降级标识（`/api/ecosystem/telemetry` 展示 `redis7` 或 `json_fallback`）。
