# BeeBridge 4.1.0 开发副本设计索引

从 [交接指南](docs/superpowers/AGENT_HANDOFF.md) 开始。产品约束以 [六角色设计](docs/superpowers/specs/2026-12-23-six-roles-design.md) 为准。计划不代表功能已经交付，已验证项以 [开发状态](docs/superpowers/STATUS.md) 和各工单记录为准。

## 运行边界

- 控制台后端位于 `apps/ops_console/backend`。操作请求进入工作流或应用适配器。消息式 ERP 入口位于 `packages/swarm_agents`。两者依赖 `packages/openjiuwen_legacy_mcp` 中的领域代码，后者不得反向导入应用。
- 业务结果取决于目标记录。回执、模拟验证和审计文件写入分别存证。应用代码或测试通过均不能证明某笔真实交易成功。
- 此副本不带原包的运行库、用户配置和凭据。测试使用合成单据与临时存储。实际账套、模型、Redis、原生窗口、生产切换和业务补偿需要单独授权与验证。

## 本地离线回归

在开发副本根目录使用 PowerShell。首次创建环境时执行前三行，已有环境可从设置浏览器位置开始。依赖安装需要包源，测试无需连接业务系统。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c requirements.lock pytest pytest-asyncio pytest-timeout fastapi pydantic httpx cryptography PyYAML beautifulsoup4 python-multipart python-dotenv pymysql prometheus-client websockets uvicorn redis pillow playwright openjiuwen workswarm mcp
.\.venv\Scripts\python.exe -m pip check
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path (Resolve-Path .venv).Path 'ms-playwright'
.\.venv\Scripts\python.exe -m playwright install --only-shell chromium
$env:PYTHONUTF8 = '1'
$env:HF_HUB_OFFLINE = '1'
$env:REDIS_URL = ''
$cases = (Get-Content docs/superpowers/handoffs/offline-tests.txt -Raw).Trim() -split '\s+'
.\.venv\Scripts\python.exe -m pytest -q @cases
node --test tests/draft.test.mjs tests/scope.test.mjs tests/runLabel.test.mjs tests/catalog.test.mjs
```

测试清单逐个列出本地可运行的用例。含原生桌面、外部模型或真实服务依赖的套件未整体纳入清单。浏览器用例使用本地 HTML 或拦截全部页面请求。开发副本保留便携包的前端产物。手动 CI 工作流仅提供同一组检查，不含发布或部署。
