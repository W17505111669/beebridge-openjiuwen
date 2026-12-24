"""Build Windows releases from an explicit list of committed product files and pinned vendor artifacts."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tomllib
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_TOP_DIR = "beebridge-portable"
PYTHON = "python.3.11.9.nupkg"
PYTHON_HASH = "9283876d58c017e0e846f95b490da3bca0fc0a6ee1134b2870677cfb7eec3c67"
CHECKSUMS = "SHA256SUMS.txt"
FILES = "scripts/portable-files.txt"
BROWSER = "scripts/portable-browser.lock"
LOCK = "requirements-win311.lock"
DIST = "apps/ops_console/frontend/dist/"
SECRET = re.compile(rb"sk-[A-Za-z0-9_-]{24,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN (?:RSA |EC )?PRIVATE KEY-----")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _safe(name):
    parts = name.split("/")
    return not any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in parts) and not re.search(
        r'[\\:\x00-\x1f<>|?*"]', name)


def _should_skip_file(name):
    # This public CA bundle comes only from the hash-pinned CPython archive.
    if name == "runtime/Lib/site-packages/pip/_vendor/certifi/cacert.pem":
        return False
    return not _safe(name) or bool(set(name.lower().split("/")) & {
        ".git", ".env", ".runtime", ".venv", "node_modules", "__pycache__", ".order-demo", "frontend_src",
        "logs", ".pytest_cache", "browser_profile", "cdp_browser_profile", "user_settings.json", "vault.enc.json",
    }) or name.lower().endswith((".pyc", ".tsbuildinfo", ".db", ".sqlite", ".sqlite3", ".jsonl", ".log",
                                ".pem", ".key", ".xlsx", ".db-wal", ".db-shm", ".pyo", ".env.local"))


def _collect_source_files(source_root):
    names = (source_root / FILES).read_text("utf8").splitlines()
    if len(names) != len(set(n.casefold() for n in names)):
        raise ValueError("Duplicate release path")
    files = []
    for name in names:
        file = source_root / name
        if _should_skip_file(name) or not file.is_file() or file.resolve() != file.absolute():
            raise ValueError(f"Missing or invalid release file: {name}")
        files.append((file, name))
    html = (source_root / DIST / "index.html").read_text("utf8")
    assets = set(re.findall(r'(?:src|href)="/(assets/[^"]+)"', html))
    if not assets or {DIST + a for a in assets} != {n for n in names if n.startswith(DIST + "assets/")}:
        raise ValueError("Frontend assets do not match index.html")
    return files


def audit_portable_zip(zip_path, *, host_env_path=None, expected=None):
    """Read back the final bytes. Never open the operator's .env or extract an unverified archive."""
    errors = []
    allowed = set((ROOT / FILES).read_text("utf8").splitlines()) | {"release.json", CHECKSUMS}
    prefix = ARCHIVE_TOP_DIR + "/"
    with ZipFile(zip_path) as archive:
        entries = archive.namelist()
        seen = Counter(name.casefold() for name in entries)
        actual = {}
        for path in entries:
            name = path.removeprefix(prefix)
            if (not path.startswith(prefix) or _should_skip_file(name) or seen[path.casefold()] > 1
                    or (name not in allowed and not name.startswith(("runtime/", "wheels/", "offline/browser/")))):
                errors.append("Unexpected file: " + path)
                continue
            if name == CHECKSUMS:
                continue
            with archive.open(path) as stream:
                actual[name] = file_hash(stream)
        if prefix + CHECKSUMS not in entries or not allowed - {CHECKSUMS} <= actual.keys():
            errors.append("Missing manifest or product files")
        elif archive.read(prefix + CHECKSUMS) != manifest(actual):
            errors.append("Manifest mismatch")
        if expected is not None and actual != expected:
            errors.append("Archive differs from staged release")
    return errors


def manifest(hashes):
    return "".join(f"{hashes[n]}  {n}\n" for n in sorted(hashes)).encode("utf8")


def product(root):
    names = [rel for _, rel in _collect_source_files(root)]
    version = tomllib.loads((root / "pyproject.toml").read_text("utf8"))["project"]["version"]
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)
    head = git("rev-parse", "HEAD").decode().strip()
    tracked = [*names, FILES, BROWSER, "scripts/build_portable_backup.py"]
    git("diff", "--quiet", head, "--", *tracked)
    git("ls-files", "--error-unmatch", "--", *tracked)
    # Archive the commit, not the checkout. Local .env, settings, history and caches are never read.
    with ZipFile(io.BytesIO(git("archive", "--format=zip", head, "--", *names))) as src:
        files = {n: src.read(n) for n in names}
    for name, payload in files.items():
        if SECRET.search(payload) or re.search(rb"[A-Za-z]:[\\/]Users[\\/][^\\/]+[\\/]", payload, re.I):
            raise ValueError(f"Unexpected credential or local user path in {name}")
        if name.endswith(".bat"):
            if b"BeeBridge " + ".".join(version.split(".")[:2]).encode() not in payload:
                raise ValueError("Release mismatch: " + name)
            files[name] = payload.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if re.search(rb"(?m)^\w*(?:PASSWORD|API_KEY|VAULT_KEY|TOKEN)=[^\s]+", files[".env.example"]):
        raise ValueError("Portable credentials must be empty")
    return version, head, files


def vendor_files(assets, lock, offline):
    """Only accept the approved Python archive, exact wheel hashes and individual browser files."""
    runtime = assets / PYTHON
    with runtime.open("rb") as f:
        if file_hash(f) != PYTHON_HASH:
            raise ValueError("CPython distribution hash mismatch")
        f.seek(0)
        with ZipFile(f) as src:
            for name in sorted(src.namelist()):
                if name.startswith("tools/") and not name.endswith("/"):
                    yield "runtime/" + name[6:], src.read(name)
    pending = set(re.findall(r"--hash=sha256:([a-f0-9]{64})", lock.decode("ascii")))
    if not pending:
        raise ValueError("No locked wheels")
    for path in sorted((assets / "wheels").glob("*.whl")):
        data = path.read_bytes()
        checksum = sha(data)
        if checksum not in pending:
            raise ValueError(f"Unapproved wheel: {path.name}")
        pending.remove(checksum)
        yield "wheels/" + path.name, data
    if pending:
        raise ValueError(f"Missing {len(pending)} wheels")
    if offline:
        for line in (ROOT / BROWSER).read_text("utf8").splitlines():
            checksum, name = line.split("  ", 1)
            if not _safe(name):
                raise ValueError(name)
            data = (assets / "browser" / name).read_bytes()
            if sha(data) != checksum:
                raise ValueError(f"Browser file hash mismatch: {name}")
            yield "offline/browser/" + name, data


def build(out, assets, offline):
    version, head, files = product(ROOT)
    mode = "Offline" if offline else "Online"
    files["release.json"] = (json.dumps(dict(version=version, commit=head, edition=mode,
                                             python="3.11.9", platform="win_amd64",
                                             chromium="159.0.8154.6", revision="1255"), indent=2) + "\n").encode()
    out.mkdir(parents=True, exist_ok=False)
    target = out / ARCHIVE_TOP_DIR
    final = out / f"BeeBridge-{version}-Win64-{mode}.zip"
    path = final.with_suffix(".zip.partial")
    hashes = {}
    with ZipFile(path, "x") as archive:
        def add(name, data):
            if _should_skip_file(name) or name in hashes:
                raise ValueError("Invalid path: " + name)
            info = ZipInfo(f"{ARCHIVE_TOP_DIR}/{name}", date_time=(2026, 12, 24, 0, 0, 0))
            info.compress_type = ZIP_STORED if name.endswith(".whl") else ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compresslevel=3)
            hashes[name] = sha(data)

        for item in sorted(files.items()):
            add(*item)
        for item in vendor_files(assets, files[LOCK], offline):
            add(*item)
        add(CHECKSUMS, manifest(hashes))
    expected = {n: h for n, h in hashes.items() if n != CHECKSUMS}
    errors = audit_portable_zip(path, expected=expected)
    if errors:
        raise ValueError(errors)
    with ZipFile(path) as archive:
        archive.extractall(out)
    if {f.relative_to(target).as_posix() for f in target.rglob("*") if f.is_file()} != hashes.keys():
        raise ValueError("Unexpected files after extraction")
    for name, checksum in hashes.items():
        with (target / name).open("rb") as f:
            if file_hash(f) != checksum:
                raise ValueError(name)
    with path.open("rb") as f:
        checksum = file_hash(f)
    path = path.rename(final)
    (out / "SHA256SUMS.txt").write_bytes(manifest({**{ARCHIVE_TOP_DIR + "/" + k: v for k, v in hashes.items()},
                                                   path.name: checksum}))
    print(json.dumps(dict(zip=str(path), bytes=path.stat().st_size, files=len(hashes), sha256=checksum, commit=head)))
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True, help="Pinned CPython, wheels/ and browser/")
    parser.add_argument("--out-dir", type=Path, required=True, help="New directory, must not exist")
    parser.add_argument("--offline", action="store_true", help="Include full and headless Chromium")
    args = parser.parse_args()
    build(args.out_dir.resolve(), args.assets.resolve(), args.offline)
