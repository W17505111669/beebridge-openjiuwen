"""Step 24：复赛提交包（≤500MB）安全脱敏扫描与终审打包脚本。"""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".runtime"}
EXCLUDE_FILES = {".env", "legacy_targets.db"}
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
]


def scan_for_secrets(root: Path) -> list[str]:
    findings: list[str] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if any(part in EXCLUDE_DIRS for part in p.parts) or p.name in EXCLUDE_FILES:
            continue
        if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".mp4", ".zip", ".db", ".pyc"}:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                findings.append(f"{p.relative_to(root)} matched {pat.pattern}")
    return findings


def build_zip(output_zip: Path) -> None:
    leaks = scan_for_secrets(ROOT)
    if leaks:
        print("SECRET SCAN FAILED:", leaks)
        sys.exit(1)

    output_zip.parent.mkdir(parents=True, exist_ok=True)
    file_count = 0
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(ROOT.rglob("*")):
            if not p.is_file():
                continue
            if any(part in EXCLUDE_DIRS for part in p.parts) or p.name in EXCLUDE_FILES:
                continue
            if p.resolve() == output_zip.resolve():
                continue
            arcname = f"beebridge-openjiuwen/{p.relative_to(ROOT)}"
            zf.write(p, arcname=arcname)
            file_count += 1

    size_mb = output_zip.stat().st_size / (1024 * 1024)
    if size_mb > 500.0:
        print(f"PACKAGE TOO LARGE: {size_mb:.2f}MB > 500MB")
        sys.exit(1)
    print(f"SUBMISSION PACKAGE READY ({file_count} files, {size_mb:.2f}MB < 500MB, 0 secrets found)")


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "openJiuwen创新大赛复赛作品_U一点难队.zip"
    build_zip(out)
