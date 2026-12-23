# BeeBridge v4.1 便携备份迁移指南

本备份包仅包含 BeeBridge v4.1 运行、测试、开发与可选容器部署所需的全部核心内容，已剔除本机 `.venv`、`node_modules`、浏览器缓存、运行日志、演示视频/PPT 及个人密钥 `.env`，解压后可安全迁移至任意新电脑。

## 1. Windows 新电脑 3 步快速启动（无需 Node.js）

> 包内已预置编译完成的前端静态产物 `apps/ops_console/frontend/dist/`，普通使用无需安装 Node.js。

1. 将本压缩包解压到任意英文或中文路径（例如 `D:\BeeBridge`）。
2. 确保本机已安装 **Python 3.11 / 3.12 / 3.13**（推荐 3.12，安装时勾选 *Add Python to PATH*）。
3. 直接双击 **`Start-BeeBridge.bat`**（首次启动会自动调用 `Setup-BeeBridge.bat` 创建 `.venv`、安装依赖、下载 Playwright Chromium 内核，并从 `.env.example` 生成 `.env`，随后自动拉起控制台桌面窗口）。

> 也可以先单独双击 **`Setup-BeeBridge.bat`** 完成环境初始化，再双击 **`Start-BeeBridge.bat`** 启动。

## 2. 配置大模型密钥（DeepSeek / DashScope / 智谱 / OpenAI / Ollama）

启动后有两种方式任选其一：
- **推荐（界面配置）**：进入左侧「设置中心」，选择服务商预设（默认推荐 `https://api.deepseek.com` + `deepseek-flash` 多模态模型），填写 API Key 后保存；密钥会通过 Fernet Vault 加密保存在本机 `apps/ops_console/backend/.runtime/vault.enc.json`。
- **配置文件**：编辑根目录 `.env`，填写 `LLM_API_KEY` 与 `VLM_API_KEY` 后重启控制台。

## 3. Linux / macOS 手动启动

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.lock
pip install --no-deps -e .
playwright install chromium
cp .env.example .env
python scripts/launch_beebridge.py
```

## 4. 可选：重新构建前端源码

如需二次开发界面（包内保留了完整 `apps/ops_console/frontend_src/`）：

```bash
cd apps/ops_console/frontend_src
npm install
npm run build
```

## 5. 可选：Docker 全栈部署（Dolibarr + MariaDB + Redis）

包内保留了 `Dockerfile`、`docker-compose.yml` 与 `docker/` 初始化脚本，执行：

```bash
docker compose up -d
```

> 默认免 Docker 模式即可直接使用内置报销门户（`legacy-expense-portal`）、任意外部 Web 表单及 Windows 原生桌面软件控制。

## 6. 包含内容摘要

- 启动与安装：`Start-BeeBridge.bat`、`Setup-BeeBridge.bat`、`.env.example`、`pyproject.toml`、`requirements.lock`
- 后端与智能体引擎：`packages/`（仅保留干净基线 `SKILL.md`，不含历史演化归档）
- 应用与预构建前端：`apps/`（含 `frontend/dist/` 与无 `node_modules` 的 `frontend_src/`）
- 核心运维脚本：`scripts/`（已剔除比赛打包、录屏、PPT 与截图脚本）
- 基准与核心文档：`benchmarks/`、`docker/`、`docs/architecture.md`、`docs/deployment.md`、`docs/technical_solution.md`
- 默认运行时配置：`apps/ops_console/backend/.runtime/user_settings.json`（默认 `resident` 常驻可视浏览器模式）
- 自动化测试：`tests/`（已剔除比赛交付合规测试 `test_pack_submission_compliance.py`）
