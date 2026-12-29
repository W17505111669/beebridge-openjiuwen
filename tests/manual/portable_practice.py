"""Stage one independent teaching exercise from the local release allowlist."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from order_isolation import environment, product_hashes, stage_product

MANUAL = Path(__file__).resolve().parent
ROOT = MANUAL.parents[1]

EXERCISES = {
    "binding": ("Practice", ("DispatchDesk.cs",)),
    "orders": ("Orders", ()),
    "studio": ("Teaching", ("run_studio_practice.py",)),
    "transfer": ("Transfer", ("run_studio_practice.py", "run_transfer_practice.py",
                             "transfer_fixture.py", "TransferDesk.cs", "TransferSource.cs")),
}


def prepare(exercise):
    kind, extra = EXERCISES[exercise]
    work = Path(tempfile.mkdtemp(prefix=f"BeeBridge-{kind}-", dir=ROOT.parent))
    source = work / "src"
    stage_product(ROOT, source, product_hashes(ROOT))
    for file in extra:
        item = MANUAL / file
        if not item.is_file() or item.resolve() != item:
            raise RuntimeError(f"Missing practice resource {file}")
        shutil.copyfile(item, source / "tests/manual" / file)
    if exercise == "orders":
        (work / ".qa-orders").write_text("isolated sales orders", encoding="ascii")
        (work / ".fixture-size").write_text("10", encoding="ascii")
    else:
        shutil.copyfile(source / ".env.example", source / ".env")
    if exercise == "studio":
        exe = ROOT.parent / "lab/FormLabPro.exe"
        if (ROOT / ".git").exists() and not exe.is_file():
            exe = ROOT.parent / "FormLab-Pro/FormLabPro.exe"
        if exe.resolve() != exe or not exe.is_file():
            raise RuntimeError("Missing FormLab Pro")
        shutil.copyfile(exe, work / exe.name)
    env = environment(work)
    env.update(BEEBRIDGE_LOCAL_NO_AUTH="true", BEEBRIDGE_LOCAL_ONLY="true")
    print("本轮模拟练习目录", work, flush=True)
    return work, source, env


def orders():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8778)
    parser.add_argument("--check", action="store_true")
    options = parser.parse_args()
    work, source, env = prepare("orders")
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", "-u", "tests/manual/run_order_console.py",
           "--plans", "--port", str(options.port)]
    return subprocess.call(cmd + (["--check"] if options.check else []), cwd=source, env=env)


if __name__ == "__main__":
    sys.exit(orders())
