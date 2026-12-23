"""Build a clean, secret-free, cross-PC portable backup archive for BeeBridge v4.1."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import logging
from pathlib import Path
import re
import shutil
import zipfile
from typing import Dict, List, Set, Tuple

logger = logging.getLogger("beebridge.portable")

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_TOP_DIR = "beebridge-portable"

ROOT_FILES: Tuple[str, ...] = (
    "Start-BeeBridge.bat",
    "Setup-BeeBridge.bat",
    ".env.example",
    "pyproject.toml",
    "requirements.lock",
    "LICENSE",
    "Dockerfile",
    "docker-compose.yml",
    ".dockerignore",
    ".gitignore",
)

CORE_DOCS: Tuple[str, ...] = (
    "docs/architecture.md",
    "docs/deployment.md",
    "docs/technical_solution.md",
)

CORE_SCRIPTS: Tuple[str, ...] = (
    "scripts/launch_beebridge.py",
    "scripts/build_portable_backup.py",
    "scripts/generate_profile.py",
    "scripts/cleanup_dirty_records.py",
    "scripts/demo_desktop_bridge.py",
    "scripts/healthcheck.ps1",
    "scripts/healthcheck.sh",
    "scripts/start_real_legacy_stack.ps1",
    "scripts/start_real_legacy_stack.sh",
    "scripts/start_redis_wsl.ps1",
)

EXCLUDED_TEST_FILES: Set[str] = {
    "tests/test_pack_submission_compliance.py",
}

EXCLUDED_DIR_NAMES: Set[str] = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    ".venv-sota",
    "node_modules",
    ".vite",
    ".git",
    "backups",
    "graphify-out",
}

EXCLUDED_SUFFIXES: Set[str] = {
    ".pyc",
    ".pyo",
    ".pyd",
    ".db",
    ".sqlite",
    ".sqlite3",
}

FORBIDDEN_ARCHIVE_MARKERS: Tuple[str, ...] = (
    "/.env",
    "vault.enc.json",
    "cdp_browser_profile",
    "browser_profile",
    "node_modules",
    ".venv/",
    "demo_video.mp4",
    "defense.pptx",
    ".skill.zip",
    "desktop-auto-cheat-engine",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
)

SECRET_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
)

PLACEHOLDER_VALUES: Set[str] = {
    "",
    "your_api_key_here",
    "your_vlm_api_key_here",
    "changeme",
    "placeholder",
    "replace_me",
    "example",
}

TEXT_SCAN_SUFFIXES: Set[str] = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".mjs",
    ".css",
    ".html",
    ".json",
    ".md",
    ".toml",
    ".yml",
    ".yaml",
    ".env",
    ".example",
    ".bat",
    ".ps1",
    ".sh",
    ".sql",
    ".txt",
    ".csv",
}

DEFAULT_PORTABLE_SETTINGS: Dict[str, object] = {
    "browser_mode": "resident",
    "browser_channel": "auto",
    "cdp_url": "http://127.0.0.1:9222",
    "llm_provider": "deepseek",
    "llm_base_url": "",
    "llm_model_name": "",
    "vlm_base_url": "",
    "vlm_model_name": "",
    "high_amount_threshold": 50000.0,
    "developer_mode": False,
}

PORTABLE_GUIDE_MD = """# BeeBridge v4.1 便携备份迁移指南

本备份包仅包含 BeeBridge v4.1 运行、测试、开发与可选容器部署所需的全部核心内容，已剔除本机 `.venv`、`node_modules`、浏览器缓存、运行日志、演示视频/PPT 及个人密钥 `.env`，解压后可安全迁移至任意新电脑。

## 1. Windows 新电脑 3 步快速启动（无需 Node.js）

> 包内已预置编译完成的前端静态产物 `apps/ops_console/frontend/dist/`，普通使用无需安装 Node.js。

1. 将本压缩包解压到任意英文或中文路径（例如 `D:\\BeeBridge`）。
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
"""


def _load_host_env_secrets(env_path: Path) -> List[Tuple[str, str]]:
    if not env_path.is_file():
        return []
    found: List[Tuple[str, str]] = []
    sensitive_tokens = ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "PASS", "PRIVATE")
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        clean_k = key.strip()
        clean_v = val.strip().strip('"').strip("'")
        if len(clean_v) >= 12 and any(tok in clean_k.upper() for tok in sensitive_tokens):
            if clean_v.lower() not in PLACEHOLDER_VALUES and not clean_v.startswith("${"):
                found.append((clean_k, clean_v))
    return found


def _should_skip_file(rel_posix: str) -> bool:
    parts = rel_posix.split("/")
    if any(part in EXCLUDED_DIR_NAMES for part in parts):
        return True
    low = rel_posix.lower()
    if any(low.endswith(suf) for suf in EXCLUDED_SUFFIXES):
        return True
    if "/.runtime/" in f"/{rel_posix}":
        return True
    if rel_posix.startswith("packages/swarm_agents/skills/"):
        if rel_posix.startswith("packages/swarm_agents/skills/desktop-auto-cheat-engine/"):
            return True
        if any(seg in parts for seg in ("archive", "history", "evolution")):
            return True
        if parts[-1] == "evolutions.json" or low.endswith(".skill.zip"):
            return True
        if parts[-1] != "SKILL.md" and parts[-1] != "__init__.py":
            return True
    if rel_posix in EXCLUDED_TEST_FILES:
        return True
    if rel_posix.endswith(".sqlite-wal") or rel_posix.endswith(".sqlite-shm"):
        return True
    return False


def _collect_source_files(source_root: Path) -> List[Tuple[Path, str]]:
    collected: Dict[str, Path] = {}

    for rel in ROOT_FILES:
        fp = source_root / rel
        if not fp.is_file():
            raise FileNotFoundError(f"Required root file missing: {fp}")
        collected[rel] = fp

    for rel in CORE_DOCS:
        fp = source_root / rel
        if fp.is_file():
            collected[rel] = fp
        else:
            logger.warning("Optional core doc missing, skipping: %s", rel)

    for rel in CORE_SCRIPTS:
        fp = source_root / rel
        if fp.is_file():
            collected[rel] = fp
        else:
            logger.warning("Optional core script missing, skipping: %s", rel)

    for tree_name in ("packages", "apps", "benchmarks", "docker", "tests"):
        base = source_root / tree_name
        if not base.exists():
            continue
        for fp in sorted(base.rglob("*")):
            if not fp.is_file():
                continue
            rel_posix = fp.relative_to(source_root).as_posix()
            if _should_skip_file(rel_posix):
                continue
            collected[rel_posix] = fp

    return [(fp, rel) for rel, fp in sorted(collected.items())]


def _write_utf8_bytes(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    zi = zipfile.ZipInfo(arcname)
    zi.date_time = (2026, 12, 22, 12, 0, 0)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.flag_bits |= 0x800
    zi.external_attr = 0o644 << 16
    zf.writestr(zi, data)


def _write_utf8_file(zf: zipfile.ZipFile, src: Path, arcname: str) -> None:
    zi = zipfile.ZipInfo.from_file(src, arcname)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.flag_bits |= 0x800
    zf.writestr(zi, src.read_bytes())


def audit_portable_zip(zip_path: Path, *, host_env_path: Path) -> List[str]:
    """Validate archive hygiene, zero secret leaks, and prebuilt frontend presence."""
    errors: List[str] = []
    host_secrets = _load_host_env_secrets(host_env_path)
    # Ignore well-known dev example defaults present in .env.example / source code
    example_values: Set[str] = set()
    example_path = host_env_path.parent / ".env.example"
    if example_path.is_file():
        for _, v in _load_host_env_secrets(example_path):
            example_values.add(v)
    real_secrets = [(k, v) for k, v in host_secrets if v not in example_values]

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        required = (
            f"{ARCHIVE_TOP_DIR}/Start-BeeBridge.bat",
            f"{ARCHIVE_TOP_DIR}/Setup-BeeBridge.bat",
            f"{ARCHIVE_TOP_DIR}/README.md",
            f"{ARCHIVE_TOP_DIR}/.env.example",
            f"{ARCHIVE_TOP_DIR}/PORTABLE_GUIDE.md",
            f"{ARCHIVE_TOP_DIR}/apps/ops_console/frontend/dist/index.html",
            f"{ARCHIVE_TOP_DIR}/apps/ops_console/backend/.runtime/user_settings.json",
            f"{ARCHIVE_TOP_DIR}/scripts/launch_beebridge.py",
        )
        for req in required:
            if req not in names:
                errors.append(f"Missing required portable entry: {req}")
            elif zf.getinfo(req).file_size == 0:
                errors.append(f"Required portable entry is empty: {req}")

        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename
            if not name.isascii() and (info.flag_bits & 0x800) == 0:
                errors.append(f"Missing UTF-8 flag on non-ASCII entry: {name}")
            if name.endswith("/.env"):
                errors.append(f"Forbidden live .env included: {name}")
            for marker in FORBIDDEN_ARCHIVE_MARKERS:
                if marker == "/.env":
                    continue
                if marker in name:
                    errors.append(f"Forbidden item included ({marker}): {name}")
            if Path(name).suffix.lower() in EXCLUDED_SUFFIXES:
                errors.append(f"Forbidden binary/db/cache suffix included: {name}")
            if Path(name).suffix.lower() in TEXT_SCAN_SUFFIXES or name.endswith(".env.example"):
                text = zf.read(name).decode("utf-8", errors="ignore")
                for pat in SECRET_PATTERNS:
                    if pat.search(text):
                        errors.append(f"Secret regex match in {name}: {pat.pattern}")
                for key_name, secret_val in real_secrets:
                    if secret_val in text:
                        errors.append(f"Host .env secret leak ({key_name}) in {name}")

    return errors


def build_portable_zip(
    out_dir: Path,
    *,
    source_root: Path = ROOT,
    extra_out_dirs: List[Path] | None = None,
) -> Tuple[Path, int, int, List[Path]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = out_dir / f"BeeBridge_v4.1_Portable_{ts}.zip"

    files = _collect_source_files(source_root)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src, rel in files:
            _write_utf8_file(zf, src, f"{ARCHIVE_TOP_DIR}/{rel}")
        _write_utf8_bytes(zf, f"{ARCHIVE_TOP_DIR}/PORTABLE_GUIDE.md", PORTABLE_GUIDE_MD.encode("utf-8"))
        _write_utf8_bytes(zf, f"{ARCHIVE_TOP_DIR}/README.md", PORTABLE_GUIDE_MD.encode("utf-8"))
        _write_utf8_bytes(
            zf,
            f"{ARCHIVE_TOP_DIR}/apps/ops_console/backend/.runtime/user_settings.json",
            (json.dumps(DEFAULT_PORTABLE_SETTINGS, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        )

    errors = audit_portable_zip(zip_path, host_env_path=source_root / ".env")
    if errors:
        zip_path.unlink(missing_ok=True)
        joined = "\n  - ".join(errors)
        raise RuntimeError(f"Portable archive audit failed:\n  - {joined}")

    copies: List[Path] = []
    for extra_dir in extra_out_dirs or []:
        extra_dir.mkdir(parents=True, exist_ok=True)
        dst = extra_dir / zip_path.name
        shutil.copy2(zip_path, dst)
        copies.append(dst)

    return zip_path, len(files) + 3, zip_path.stat().st_size, copies


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    parser = argparse.ArgumentParser(description="Build a clean cross-PC portable backup ZIP for BeeBridge v4.1")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT / "backups",
        help="Output directory for the portable ZIP (default: <repo>/backups)",
    )
    parser.add_argument(
        "--extra-out",
        type=Path,
        action="append",
        default=[],
        help="Optional extra directory to mirror the generated archive into",
    )
    args = parser.parse_args()

    zip_path, count, size_bytes, copies = build_portable_zip(
        args.out_dir,
        source_root=ROOT,
        extra_out_dirs=args.extra_out,
    )
    print(f"PORTABLE_ZIP={zip_path}")
    print(f"FILES_COUNT={count}")
    print(f"SIZE_BYTES={size_bytes}")
    print(f"SIZE_MB={size_bytes / (1024 * 1024):.2f}")
    for c in copies:
        print(f"EXTRA_COPY={c}")
    print("AUDIT_PASSED=True")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
