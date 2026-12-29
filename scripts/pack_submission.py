"""Official 4.2 competition submission packager + automated compliance & link scanner."""
from __future__ import annotations

import argparse
import json
import posixpath
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
OFFICIAL_NAME = "DEMO-U一点难队-蜂桥BeeBridge"
REQUIRED_SCREENSHOTS = [
    "01_studio_standby.png",
    "02_scenario_a_healed.png",
    "03_scenario_b_hitl.png",
    "04_scenario_c_saga.png",
    "05_chaosbench_tab.png",
    "06_heterogeneous_portal.png",
    "07_ecosystem_telemetry.png",
]
FORBIDDEN_SUFFIXES = {".py", ".pyc", ".pyo", ".pyd"}
FORBIDDEN_TOP_PREFIXES = (
    "apps/",
    "packages/",
    "ecosystem_assets/",
    ".runtime/",
    ".venv/",
    ".git/",
    "node_modules/",
    "__pycache__/",
)
FORBIDDEN_PATH_PARTS = {".runtime", "__pycache__", ".venv", ".venv-sota", ".git", "node_modules"}
SECRET_REGEXES = [
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
]
LOCAL_PATH_REGEXES = [
    re.compile(r"file:///", re.IGNORECASE),
    re.compile(r"[A-Za-z]:[/\\]Users(?:[/\\]|$)", re.IGNORECASE),
    re.compile(r"(?<![A-Za-z0-9_:/])/Users/[A-Za-z0-9._-]+"),
]
STRICT_PLACEHOLDER_REGEXES = [
    re.compile(r"TODO:"),
    re.compile(r"\bTBD\b"),
    re.compile(r"YOUR_ORG"),
    re.compile(r"example\.com", re.IGNORECASE),
    re.compile(r"/PENDING"),
]
PLACEHOLDER_SECRETS = {
    "changeme",
    "your_api_key",
    "placeholder",
    "replace_me",
    "example",
    "doli_pass",
    "admin123",
    "beebridge_dev_secret_2026",
}
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_SRC_BACKTICK_PATH_RE = re.compile(
    r"(?<!\[)`((?:benchmarks|packages|apps|scripts|ecosystem_assets)/[A-Za-z0-9_.\-/]+|docs/soak_test_report\.json)`(?!\])"
)


def _is_real_url(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    u = url.strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return False
    blocked = ("YOUR_ORG", "example.com", "PENDING", "TODO:")
    return not any(b.lower() in u.lower() for b in blocked)


def load_links_config(links_path: Optional[Path] = None, repo_url: str = "", demo_url: str = "") -> Dict[str, Any]:
    data: Dict[str, Any] = {"repo_url": "", "demo_url": "", "agentic_hub_assets": {}, "community_prs": {}}
    if links_path is not None and links_path.exists():
        raw = json.loads(links_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data.update(raw)
    if repo_url.strip():
        data["repo_url"] = repo_url.strip()
    if demo_url.strip():
        data["demo_url"] = demo_url.strip()
    return data


def _load_env_secrets(env_path: Path) -> List[Tuple[str, str]]:
    if not env_path.exists():
        return []
    found: List[Tuple[str, str]] = []
    sensitive_keys = ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "PASS", "PRIVATE")
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        k = key.strip()
        v = val.strip().strip('"').strip("'")
        if len(v) >= 12 and any(tok in k.upper() for tok in sensitive_keys):
            if v.lower() not in PLACEHOLDER_SECRETS and not v.startswith("${"):
                found.append((k, v))
    return found


def _upgrade_repo_code_links(md_text: str, repo_url: str) -> str:
    base = repo_url.rstrip("/")

    def _repl(match: re.Match[str]) -> str:
        rel = match.group(1)
        kind = "tree" if rel.endswith("/") else "blob"
        return f"[`{rel}`]({base}/{kind}/main/{rel.lstrip('/')})"

    return _SRC_BACKTICK_PATH_RE.sub(_repl, md_text)


def _render_readme_for_zip(raw_text: str, links: Dict[str, Any]) -> str:
    out = raw_text.replace("[docs/ecosystem_report.md](docs/ecosystem_report.md)", "[ecosystem/ecosystem_report.md](ecosystem/ecosystem_report.md)")
    out = out.replace("(docs/ecosystem_report.md)", "(ecosystem/ecosystem_report.md)")
    out = out.replace("(docs/community_contributions/", "(ecosystem/contributions/")

    repo_url = str(links.get("repo_url") or "").strip()
    demo_url = str(links.get("demo_url") or "").strip()
    if _is_real_url(repo_url):
        out = out.replace(
            "`TODO: <https://atomgit.com/YOUR_ORG/beebridge-openjiuwen>`（提交前请替换为个人公开仓库 URL）",
            f"[{repo_url}]({repo_url})",
        )
        out = out.replace("`TODO: <https://atomgit.com/YOUR_ORG/beebridge-openjiuwen>`", f"[{repo_url}]({repo_url})")
        out = re.sub(
            r"^(> - \*\*GitHub[^*]*\*\*：).*",
            rf"\1[{repo_url}]({repo_url})",
            out,
            flags=re.MULTILINE,
        )
        out = _upgrade_repo_code_links(out, repo_url)

    if _is_real_url(demo_url):
        out = out.replace(
            "`TODO: <https://demo.beebridge.example.com>`（提交前请替换为已部署在线网址；本地可一键通过 `docker compose up -d` 启动 `http://127.0.0.1:8100`）",
            f"[{demo_url}]({demo_url})",
        )
        out = out.replace("`TODO: <https://demo.beebridge.example.com>`", f"[{demo_url}]({demo_url})")
        out = re.sub(
            r"^(> - \*\*公网(?:可体验在线 Demo 地址|静态交互演练台)[^*]*\*\*：).*",
            rf"\1[{demo_url}]({demo_url})",
            out,
            flags=re.MULTILINE,
        )

    hub_map = links.get("agentic_hub_assets") or {}
    if isinstance(hub_map, dict):
        new_lines: List[str] = []
        for line in out.splitlines():
            updated = line
            for asset_name, asset_url in hub_map.items():
                if _is_real_url(asset_url) and f"{asset_name}/" in updated and "[Agentic Hub]" not in updated:
                    updated = f"{updated} · [Agentic Hub]({asset_url.strip()})"
            new_lines.append(updated)
        out = "\n".join(new_lines) + ("\n" if out.endswith("\n") else "")
    return out


def _render_ecosystem_report_for_zip(raw_text: str, links: Dict[str, Any]) -> str:
    out = raw_text.replace("(community_contributions/", "(contributions/")
    repo_url = str(links.get("repo_url") or "").strip()
    if _is_real_url(repo_url):
        out = _upgrade_repo_code_links(out, repo_url)

    hub_map = links.get("agentic_hub_assets") or {}
    if isinstance(hub_map, dict):
        lines_out: List[str] = []
        for line in out.splitlines():
            upd = line
            for asset_name, asset_url in hub_map.items():
                if _is_real_url(asset_url) and f"`{asset_name}`" in upd and "[Hub]" not in upd:
                    upd = upd.replace(f"`{asset_name}`", f"[`{asset_name}`]({asset_url.strip()})")
            lines_out.append(upd)
        out = "\n".join(lines_out) + ("\n" if out.endswith("\n") else "")

    pr_map = links.get("community_prs") or {}
    if isinstance(pr_map, dict):
        lines_out2: List[str] = []
        for line in out.splitlines():
            upd = line
            for slug, pr_url in pr_map.items():
                if _is_real_url(pr_url) and slug in upd:
                    clean_url = pr_url.strip()
                    if re.search(r"`TODO:\s*<https?://[^>]+>`", upd):
                        upd = re.sub(r"`TODO:\s*<https?://[^>]+>`", f"[{clean_url}]({clean_url})", upd)
                    else:
                        upd = re.sub(
                            r"\[https?://github\.com/openJiuwen-ai/[^\]]+\]\(https?://github\.com/openJiuwen-ai/[^)]+\)",
                            f"[{clean_url}]({clean_url})",
                            upd,
                        )
            lines_out2.append(upd)
        out = "\n".join(lines_out2) + ("\n" if out.endswith("\n") else "")
    return out


def _find_broken_markdown_links(arcname: str, text: str, zip_entries_set: set[str]) -> List[str]:
    errors: List[str] = []
    scrubbed = _FENCED_CODE_RE.sub("", text)
    inner_file = arcname.split("/", 1)[1] if "/" in arcname else arcname
    parent_dir = posixpath.dirname(inner_file)

    for raw_target in _MD_LINK_RE.findall(scrubbed):
        target = raw_target.strip()
        if not target or target.startswith("#"):
            continue
        if target.startswith("<") and ">" in target:
            target = target[1 : target.index(">")].strip()
        else:
            # Strip optional markdown link title: path "title"
            target = re.split(r'\s+["\']', target, maxsplit=1)[0].strip()

        low = target.lower()
        if low.startswith(("http://", "https://", "mailto:")):
            continue
        target_no_frag = target.split("#", 1)[0].split("?", 1)[0].strip()
        if not target_no_frag:
            continue
        target_decoded = unquote(target_no_frag)
        joined = posixpath.normpath(posixpath.join(parent_dir, target_decoded))
        expected = f"{OFFICIAL_NAME}/{joined}" if parent_dir != "." else f"{OFFICIAL_NAME}/{target_decoded.lstrip('./')}"
        if expected not in zip_entries_set:
            # Allow directory link if README.md exists inside it
            if f"{expected.rstrip('/')}/README.md" not in zip_entries_set:
                errors.append(f"Broken relative Markdown link in {arcname}: ({raw_target}) -> missing {expected}")
    return errors


def build_official_tree(
    out_dir: Path,
    *,
    source_root: Path = ROOT,
    links: Optional[Dict[str, Any]] = None,
) -> Path:
    eff_links = links or {}
    stage_dir = out_dir / OFFICIAL_NAME
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    static_docs: Dict[Path, Path] = {
        source_root / "docs" / "architecture.md": stage_dir / "docs" / "architecture.md",
        source_root / "docs" / "technical_solution.md": stage_dir / "docs" / "technical_solution.md",
        source_root / "docs" / "deployment.md": stage_dir / "docs" / "deployment.md",
        source_root / "docs" / "soak_test_report.json": stage_dir / "docs" / "soak_test_report.json",
        source_root / "docs" / "soak_test_summary.md": stage_dir / "docs" / "soak_test_summary.md",
    }
    for src, dst in static_docs.items():
        if not src.exists():
            raise FileNotFoundError(f"Missing required official deliverable: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    optional_docs = [
        source_root / "docs" / "agentichub_publish_guide.md",
        source_root / "docs" / "flash18.md",
        source_root / "docs" / "screenshots" / "flash18-mapping.png",
    ]
    for opt_src in optional_docs:
        if opt_src.exists():
            opt_dst = stage_dir / opt_src.relative_to(source_root)
            opt_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(opt_src, opt_dst)

    upstream_prs_src = source_root / "docs" / "upstream_prs"
    if upstream_prs_src.exists():
        for pr_md in sorted(upstream_prs_src.rglob("PR_DESCRIPTION.md")):
            pr_dst = stage_dir / pr_md.relative_to(source_root)
            pr_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pr_md, pr_dst)

    # README.md + ecosystem_report.md rendered cleanly with relative links & optional external URLs
    readme_src = source_root / "README.md"
    if not readme_src.exists():
        raise FileNotFoundError(f"Missing required README.md: {readme_src}")
    (stage_dir / "README.md").write_text(
        _render_readme_for_zip(readme_src.read_text(encoding="utf-8"), eff_links),
        encoding="utf-8",
    )

    license_src = source_root / "LICENSE"
    if not license_src.exists():
        raise FileNotFoundError(f"Missing required Apache-2.0 LICENSE: {license_src}")
    shutil.copy2(license_src, stage_dir / "LICENSE")

    eco_src = source_root / "docs" / "ecosystem_report.md"
    if not eco_src.exists():
        raise FileNotFoundError(f"Missing required ecosystem_report.md: {eco_src}")
    eco_dst = stage_dir / "ecosystem" / "ecosystem_report.md"
    eco_dst.parent.mkdir(parents=True, exist_ok=True)
    eco_dst.write_text(
        _render_ecosystem_report_for_zip(eco_src.read_text(encoding="utf-8"), eff_links),
        encoding="utf-8",
    )

    # Auto-detect real PPTX / MP4 binaries vs markdown fallback
    pptx_src = source_root / "presentation" / "defense.pptx"
    pres_dir = stage_dir / "presentation"
    pres_dir.mkdir(parents=True, exist_ok=True)
    if pptx_src.exists():
        shutil.copy2(pptx_src, pres_dir / "defense.pptx")
    else:
        ppt_md = source_root / "docs" / "defense_ppt_outline.md"
        if not ppt_md.exists():
            raise FileNotFoundError(f"Missing defense_ppt_outline.md: {ppt_md}")
        shutil.copy2(ppt_md, pres_dir / "README_PPT.md")

    video_src = source_root / "demo" / "demo_video.mp4"
    demo_dir = stage_dir / "demo"
    demo_dir.mkdir(parents=True, exist_ok=True)
    if video_src.exists():
        shutil.copy2(video_src, demo_dir / "demo_video.mp4")
    else:
        vid_md = source_root / "docs" / "demo_video_storyboard.md"
        if not vid_md.exists():
            raise FileNotFoundError(f"Missing demo_video_storyboard.md: {vid_md}")
        shutil.copy2(vid_md, demo_dir / "README_VIDEO.md")

    contrib_src = source_root / "docs" / "community_contributions"
    if contrib_src.exists():
        contrib_dst = stage_dir / "ecosystem" / "contributions"
        contrib_dst.mkdir(parents=True, exist_ok=True)
        for md_file in sorted(contrib_src.glob("*.md")):
            shutil.copy2(md_file, contrib_dst / md_file.name)

    shots_dst = stage_dir / "docs" / "screenshots"
    shots_dst.mkdir(parents=True, exist_ok=True)
    for shot_name in REQUIRED_SCREENSHOTS:
        src_shot = source_root / "docs" / "screenshots" / shot_name
        if not src_shot.exists():
            raise FileNotFoundError(f"Missing required screenshot: {src_shot}")
        shutil.copy2(src_shot, shots_dst / shot_name)

    zip_path = out_dir / f"{OFFICIAL_NAME}.zip"
    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(stage_dir.rglob("*")):
            if file_path.is_file():
                rel = file_path.relative_to(stage_dir).as_posix()
                arcname = f"{OFFICIAL_NAME}/{rel}"
                zi = zipfile.ZipInfo.from_file(file_path, arcname=arcname)
                zi.flag_bits |= 0x800  # Enforce UTF-8 filename flag across Windows/Linux/macOS
                zi.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(zi, file_path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)

    return zip_path


_REPO_SOURCE_PATH_RE = re.compile(r"`((?:packages|apps|scripts|benchmarks)/[A-Za-z0-9_.\-/*{}\[\]:]+)`")


def scan_repo_markdown_source_paths(source_root: Path) -> List[str]:
    """Gate 2: Verify every backticked packages/apps/scripts/benchmarks path in repo .md files exists."""
    errors: List[str] = []
    md_files: List[Path] = []
    if (source_root / "README.md").exists():
        md_files.append(source_root / "README.md")
    for sub in ("docs", "ecosystem_assets"):
        d = source_root / sub
        if d.exists():
            md_files.extend(sorted(d.rglob("*.md")))

    for md in md_files:
        text = md.read_text(encoding="utf-8", errors="ignore")
        for hit in _REPO_SOURCE_PATH_RE.findall(text):
            clean = re.sub(r":L?\d+.*$", "", hit).rstrip("/")
            if any(ch in clean for ch in "*{}[]<>"):
                continue
            if not (source_root / clean).exists():
                rel_md = md.relative_to(source_root).as_posix()
                errors.append(f"[Gate 2] Nonexistent repo source path referenced in {rel_md}: `{hit}`")
    return errors


def collect_human_readiness_status(zip_path: Path, *, source_root: Path = ROOT) -> Dict[str, Any]:
    """Gate 4: Inventory remaining TODO links and media binary status (defense.pptx / demo_video.mp4)."""
    todo_items: List[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir() or Path(info.filename).suffix.lower() not in {".md", ".json", ".txt"}:
                continue
            txt = zf.read(info).decode("utf-8", errors="ignore")
            for idx, line in enumerate(txt.splitlines(), start=1):
                if "TODO:" in line:
                    todo_items.append(f"{info.filename}:L{idx} -> {line.strip()[:140]}")
    return {
        "todo_placeholders": todo_items,
        "defense_pptx_ready": (source_root / "presentation" / "defense.pptx").exists(),
        "demo_video_mp4_ready": (source_root / "demo" / "demo_video.mp4").exists(),
    }


def _probe_mp4_duration_sec(mp4_path: Path) -> Optional[float]:
    try:
        import subprocess
        import imageio_ffmpeg

        ff = imageio_ffmpeg.get_ffmpeg_exe()
        proc = subprocess.run([ff, "-i", str(mp4_path)], capture_output=True, text=True, timeout=15)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
        if not m:
            return None
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        return None


def run_compliance_scan(
    zip_path: Path,
    *,
    strict_final: bool = False,
    source_root: Path = ROOT,
    check_repo_paths: bool = True,
) -> List[str]:
    errors: List[str] = []
    if not zip_path.exists():
        return [f"Zip not found: {zip_path}"]

    size_mb = zip_path.stat().st_size / (1024 * 1024)
    if size_mb >= 500.0:
        errors.append(f"Archive too large: {size_mb:.2f} MB >= 500 MB limit")

    if check_repo_paths:
        errors.extend(scan_repo_markdown_source_paths(source_root))

    env_secrets = _load_env_secrets(source_root / ".env")
    seen_entries: List[str] = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        seen_entries = [info.filename for info in zf.infolist() if not info.is_dir()]
        seen_set = set(seen_entries)

        for info in zf.infolist():
            if info.is_dir():
                continue
            arc = info.filename
            # Gate 1: Verify UTF-8 encoding flag & clean roundtrip on every entry
            if (info.flag_bits & 0x800) == 0:
                errors.append(f"[Gate 1] Missing UTF-8 flag_bits (0x800) on zip entry: {arc}")
            try:
                arc.encode("utf-8").decode("utf-8")
            except UnicodeError as exc:
                errors.append(f"[Gate 1] Non-UTF-8 zip filename {arc}: {exc}")

            inner = arc.split("/", 1)[1] if "/" in arc else arc
            p = Path(inner)

            if p.name == ".env" or p.name.startswith(".env.") or any(part in FORBIDDEN_PATH_PARTS for part in p.parts):
                errors.append(f"Forbidden runtime/env/cache path in zip: {arc}")
            if p.suffix.lower() in FORBIDDEN_SUFFIXES:
                errors.append(f"Forbidden source file inside Official 4.2 zip: {arc}")
            if any(inner.startswith(prefix) for prefix in FORBIDDEN_TOP_PREFIXES):
                errors.append(f"Forbidden code directory inside Official 4.2 zip: {arc}")

            raw = zf.read(info)
            if p.suffix.lower() == ".png":
                if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) <= 10 * 1024:
                    errors.append(f"Invalid/small PNG image ({len(raw)} B): {arc}")
            elif p.suffix.lower() in {".md", ".txt", ".json", ".yaml", ".yml"}:
                text = raw.decode("utf-8", errors="ignore")
                for lrx in LOCAL_PATH_REGEXES:
                    if lrx.search(text):
                        errors.append(f"Local absolute path leak ({lrx.pattern}) detected in {arc}")
                for srx in SECRET_REGEXES:
                    if srx.search(text):
                        errors.append(f"Potential leaked credential token ({srx.pattern}) in {arc}")
                for k, sec_val in env_secrets:
                    if sec_val in text:
                        errors.append(f"Secret value from .env ({k}) leaked in {arc}")
                if strict_final:
                    for prx in STRICT_PLACEHOLDER_REGEXES:
                        if prx.search(text):
                            errors.append(f"[strict-final] Unresolved placeholder ({prx.pattern}) in {arc}")
                if p.suffix.lower() == ".md":
                    errors.extend(_find_broken_markdown_links(arc, text, seen_set))

        required_always = [
            f"{OFFICIAL_NAME}/README.md",
            f"{OFFICIAL_NAME}/LICENSE",
            f"{OFFICIAL_NAME}/docs/architecture.md",
            f"{OFFICIAL_NAME}/docs/technical_solution.md",
            f"{OFFICIAL_NAME}/docs/deployment.md",
            f"{OFFICIAL_NAME}/docs/soak_test_report.json",
            f"{OFFICIAL_NAME}/docs/soak_test_summary.md",
            f"{OFFICIAL_NAME}/ecosystem/ecosystem_report.md",
            *[f"{OFFICIAL_NAME}/docs/screenshots/{s}" for s in REQUIRED_SCREENSHOTS],
        ]
        for req in required_always:
            if req not in seen_set:
                errors.append(f"Missing required Official 4.2 zip entry: {req}")

        has_pptx = f"{OFFICIAL_NAME}/presentation/defense.pptx" in seen_set
        has_ppt_md = f"{OFFICIAL_NAME}/presentation/README_PPT.md" in seen_set
        has_mp4 = f"{OFFICIAL_NAME}/demo/demo_video.mp4" in seen_set
        has_vid_md = f"{OFFICIAL_NAME}/demo/README_VIDEO.md" in seen_set

        if not (has_pptx or has_ppt_md):
            errors.append("Missing both presentation/defense.pptx and presentation/README_PPT.md")
        if not (has_mp4 or has_vid_md):
            errors.append("Missing both demo/demo_video.mp4 and demo/README_VIDEO.md")

        if strict_final:
            if not has_pptx:
                errors.append("[strict-final] Missing required deliverable: presentation/defense.pptx")
            if not has_mp4:
                errors.append("[strict-final] Missing required deliverable: demo/demo_video.mp4")
            elif (source_root / "demo" / "demo_video.mp4").exists():
                mp4_dur = _probe_mp4_duration_sec(source_root / "demo" / "demo_video.mp4")
                if mp4_dur is not None and mp4_dur > 180.0:
                    errors.append(
                        f"[strict-final] demo/demo_video.mp4 duration {mp4_dur:.2f}s exceeds 180.0s rule limit"
                    )

        for doc_rel in (f"{OFFICIAL_NAME}/README.md", f"{OFFICIAL_NAME}/docs/technical_solution.md"):
            if doc_rel in seen_set:
                txt = zf.read(doc_rel).decode("utf-8", errors="ignore")
                if "Apache-2.0" not in txt or "GPL-3.0" not in txt:
                    errors.append(f"Missing Apache-2.0 / GPL-3.0 isolation notice in {doc_rel}")

    return errors


def build_code_archive(out_dir: Path) -> Path:
    exclude_dirs = {
        ".git",
        ".venv",
        ".venv-sota",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".runtime",
        "dist",
        "node_modules",
        ".idea",
        ".vscode",
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / "beebridge-openjiuwen-code.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in sorted(ROOT.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(ROOT)
            if any(part in exclude_dirs for part in rel.parts):
                continue
            if rel.name == ".env" or rel.suffix in {".pyc", ".log"}:
                continue
            zf.write(fp, arcname=f"beebridge-openjiuwen/{rel.as_posix()}")
    return zip_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Package BeeBridge 4.0 competition deliverables")
    parser.add_argument("--mode", choices=["official", "code"], default="official")
    parser.add_argument("--out-dir", default="dist")
    parser.add_argument("--links", default="", help="Optional JSON path with repo_url, demo_url, agentic_hub_assets, community_prs")
    parser.add_argument("--repo-url", default="", help="Override repository URL")
    parser.add_argument("--demo-url", default="", help="Override online demo URL")
    parser.add_argument("--strict-final", action="store_true", help="Fail if TODO/placeholders or PPTX/MP4 media binaries are missing")
    args = parser.parse_args()

    out_dir = ROOT / args.out_dir
    if args.mode == "code":
        zip_path = build_code_archive(out_dir)
        print(f"Code archive packaged: {zip_path} ({zip_path.stat().st_size / (1024 * 1024):.2f} MB)")
        return 0

    links_path = (ROOT / args.links) if args.links else None
    links = load_links_config(links_path=links_path, repo_url=args.repo_url, demo_url=args.demo_url)
    zip_path = build_official_tree(out_dir, source_root=ROOT, links=links)
    errors = run_compliance_scan(zip_path, strict_final=args.strict_final, source_root=ROOT)
    size_mb = zip_path.stat().st_size / (1024 * 1024)

    print(f"=== Official 4.2 Submission Archive: {zip_path} ({size_mb:.2f} MB) ===")
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in sorted(zf.infolist(), key=lambda x: x.filename):
            utf8_tag = "UTF8" if (info.flag_bits & 0x800) else "NO-UTF8"
            print(f"  [{utf8_tag}] {info.filename:<72} {info.file_size:>8} B")

    readiness = collect_human_readiness_status(zip_path, source_root=ROOT)
    print("\n=== Gate 4: Pending Manual Links & Media Binary Readiness ===")
    print(f"  presentation/defense.pptx : {'READY' if readiness['defense_pptx_ready'] else 'PENDING (fallback: presentation/README_PPT.md)'}")
    print(f"  demo/demo_video.mp4       : {'READY' if readiness['demo_video_mp4_ready'] else 'PENDING (fallback: demo/README_VIDEO.md)'}")
    print(f"  Pending TODO placeholders : {len(readiness['todo_placeholders'])}")
    for item in readiness["todo_placeholders"]:
        print(f"    - {item}")

    if errors:
        print("\n[COMPLIANCE SCAN FAILED]")
        for err in errors:
            print(f"  - {err}")
        return 1

    print(
        "\n[ALL 4 COMPLIANCE GATES PASSED] "
        "Gate1(UTF-8 flag 0x800)=OK | Gate2(100% repo paths exist)=OK | "
        "Gate3(0 broken links, 0 local paths, 0 secrets, 7/7 PNGs, Apache-2.0/GPL-3.0)=OK | "
        "Gate4(Readiness summary reported)=OK."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
