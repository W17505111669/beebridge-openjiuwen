from __future__ import annotations

import json
import zipfile
from pathlib import Path

from scripts.pack_submission import (
    OFFICIAL_NAME,
    ROOT,
    build_official_tree,
    load_links_config,
    run_compliance_scan,
)


def _create_dummy_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Valid PNG header + >10KB payload so image validator accepts fixture
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + (b"\x00" * 12000))


def test_official_pack_passes_zero_leaks_and_zero_broken_links(tmp_path: Path) -> None:
    out_dir = tmp_path / "dist"
    zip_path = build_official_tree(out_dir, source_root=ROOT, links={})
    errors = run_compliance_scan(zip_path, strict_final=False, source_root=ROOT, check_repo_paths=True)
    assert errors == [], f"Unexpected compliance scan errors: {errors}"

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert f"{OFFICIAL_NAME}/README.md" in names
        assert f"{OFFICIAL_NAME}/docs/flash18.md" in names
        assert f"{OFFICIAL_NAME}/docs/screenshots/flash18-mapping.png" in names
        assert f"{OFFICIAL_NAME}/docs/soak_test_report.json" in names
        assert f"{OFFICIAL_NAME}/docs/soak_test_summary.md" in names
        assert f"{OFFICIAL_NAME}/ecosystem/ecosystem_report.md" in names
        assert f"{OFFICIAL_NAME}/presentation/defense.pptx" in names
        assert f"{OFFICIAL_NAME}/demo/demo_video.mp4" in names
        assert f"{OFFICIAL_NAME}/presentation/README_PPT.md" not in names
        assert f"{OFFICIAL_NAME}/demo/README_VIDEO.md" not in names
        for info in zf.infolist():
            if not info.is_dir():
                assert (info.flag_bits & 0x800) != 0, f"Missing UTF-8 flag on {info.filename}"
        readme = zf.read(f"{OFFICIAL_NAME}/README.md").decode("utf-8")
        assert "[ecosystem/ecosystem_report.md](ecosystem/ecosystem_report.md)" in readme
        assert "file:///" not in readme


def test_scanner_catches_local_paths_secrets_broken_links_and_strict_final(tmp_path: Path) -> None:
    zip_path = build_official_tree(tmp_path / "dist1", source_root=ROOT, links={})
    # Verify --strict-final detects unresolved TODO links and missing media binaries on a stripped copy
    no_media_zip = tmp_path / "no_media.zip"
    with zipfile.ZipFile(zip_path, "r") as src, zipfile.ZipFile(no_media_zip, "w") as dst:
        for item in src.infolist():
            if item.filename.endswith(("defense.pptx", "demo_video.mp4")):
                continue
            dst.writestr(item, src.read(item))
        zi_ppt = zipfile.ZipInfo(f"{OFFICIAL_NAME}/presentation/README_PPT.md")
        zi_ppt.flag_bits |= 0x800
        dst.writestr(zi_ppt, b"# PPT\n\nTODO: <https://example.com/PENDING>\n")
        zi_vid = zipfile.ZipInfo(f"{OFFICIAL_NAME}/demo/README_VIDEO.md")
        zi_vid.flag_bits |= 0x800
        dst.writestr(zi_vid, b"# VIDEO\n")

    strict_errors = run_compliance_scan(no_media_zip, strict_final=True, source_root=ROOT)
    assert any("TODO:" in e for e in strict_errors)
    assert any("defense.pptx" in e for e in strict_errors)
    assert any("demo_video.mp4" in e for e in strict_errors)

    # Inject violations into a tampered zip copy
    fake_ghp = "ghp_" + "abc123def456" * 3
    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(zip_path, "r") as src, zipfile.ZipFile(bad_zip, "w") as dst:
        for item in src.infolist():
            raw = src.read(item)
            if item.filename == f"{OFFICIAL_NAME}/docs/deployment.md":
                raw += (
                    "\nfile:///c:/Users/tester/secret "
                    "[missing](docs/nonexistent.png) "
                    f"{fake_ghp}\n"
                ).encode("utf-8")
            dst.writestr(item, raw)

    errs = run_compliance_scan(bad_zip, strict_final=False, source_root=ROOT)
    assert any("Local absolute path leak" in e for e in errs)
    assert any("ghp_" in e for e in errs)
    assert any("Broken relative Markdown link" in e for e in errs)


def test_links_json_and_media_replacement_strict_final_passes(tmp_path: Path) -> None:
    # Prepare isolated mirror workspace from ROOT docs + synthetic pptx & mp4
    ws = tmp_path / "repo"
    (ws / "docs" / "screenshots").mkdir(parents=True)
    (ws / "docs" / "community_contributions").mkdir(parents=True)
    (ws / "presentation").mkdir(parents=True)
    (ws / "demo").mkdir(parents=True)

    (ws / "LICENSE").write_text((ROOT / "LICENSE").read_text(encoding="utf-8"), encoding="utf-8")
    for rel in (
        "README.md",
        "docs/architecture.md",
        "docs/flash18.md",
        "docs/technical_solution.md",
        "docs/deployment.md",
        "docs/soak_test_report.json",
        "docs/soak_test_summary.md",
        "docs/ecosystem_report.md",
        "docs/defense_ppt_outline.md",
        "docs/demo_video_storyboard.md",
    ):
        (ws / rel).write_text((ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")

    for md in (ROOT / "docs" / "community_contributions").glob("*.md"):
        (ws / "docs" / "community_contributions" / md.name).write_text(md.read_text(encoding="utf-8"), encoding="utf-8")

    for s in (ROOT / "docs" / "screenshots").glob("*.png"):
        _create_dummy_png(ws / "docs" / "screenshots" / s.name)

    (ws / "presentation" / "defense.pptx").write_bytes(b"PK\x03\x04pptx-stub")
    (ws / "demo" / "demo_video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")

    links_cfg = {
        "repo_url": "https://atomgit.com/u1diannan/beebridge-openjiuwen",
        "demo_url": "https://beebridge-live.u1diannan.cn",
        "agentic_hub_assets": {
            "openjiuwen-connector-legacy-mcp": "https://openjiuwen.cn/hub/connector-legacy-mcp",
            "openjiuwen-plugin-redis-checkpointer": "https://openjiuwen.cn/hub/redis-checkpointer",
            "openjiuwen-plugin-conch-shadow-twin": "https://openjiuwen.cn/hub/conch-shadow-twin",
            "openjiuwen-swarmskill-self-healing-ops": "https://openjiuwen.cn/hub/self-healing-ops",
        },
        "community_prs": {
            "01_bugfix_pr_mcp_stdio_stdout_pollution": "https://gitcode.com/openJiuwen/agent-core/pull/901",
            "02_feature_pr_redis_base_kv_store": "https://gitcode.com/openJiuwen/agent-core/pull/902",
            "03_feature_rfc_shadow_sandbox_rail": "https://gitcode.com/openJiuwen/jiuwenswarm/issues/903",
        },
    }
    links_file = ws / "submission_links.json"
    links_file.write_text(json.dumps(links_cfg), encoding="utf-8")

    links = load_links_config(links_path=links_file)
    zip_path = build_official_tree(tmp_path / "out", source_root=ws, links=links)
    errors = run_compliance_scan(zip_path, strict_final=True, source_root=ws, check_repo_paths=False)
    assert errors == [], f"strict-final failed unexpectedly: {errors}"

    # Verify Gate 2 catches nonexistent source path in markdown
    (ws / "docs" / "ecosystem_report.md").write_text("bad path `packages/does_not_exist/fake.py`\n", encoding="utf-8")
    gate2_errs = run_compliance_scan(zip_path, strict_final=True, source_root=ws, check_repo_paths=True)
    assert any("[Gate 2]" in e for e in gate2_errs)

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert f"{OFFICIAL_NAME}/presentation/defense.pptx" in names
        assert f"{OFFICIAL_NAME}/demo/demo_video.mp4" in names
        assert f"{OFFICIAL_NAME}/presentation/README_PPT.md" not in names
        assert f"{OFFICIAL_NAME}/demo/README_VIDEO.md" not in names

        readme = zf.read(f"{OFFICIAL_NAME}/README.md").decode("utf-8")
        assert "https://atomgit.com/u1diannan/beebridge-openjiuwen/blob/main/benchmarks/legacyui_chaosbench/results/chaosbench_external_sota.json" in readme
        assert "https://beebridge-live.u1diannan.cn" in readme
        assert "https://openjiuwen.cn/hub/connector-legacy-mcp" in readme

        eco = zf.read(f"{OFFICIAL_NAME}/ecosystem/ecosystem_report.md").decode("utf-8")
        assert "https://gitcode.com/openJiuwen/agent-core/pull/901" in eco
