from pathlib import Path
import pytest
import importlib.util

def load():
    spec=importlib.util.spec_from_file_location("studio_launch",Path(__file__).parents[1]/"scripts/nocode_console.py")
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("url,method,ok",[
    ("/","GET",True),("/api/health","GET",True),("/api/settings","POST",False),
    ("/api/nocode","GET",True),("/api/nocode/command","POST",True),
    ("/api/nocode/sheet","POST",True),("/api/nocode/upload","POST",False),
    ("/api/desktop/auto-run","POST",False),("/api/approvals","POST",False),
    ("/api/other","GET",False)])
def test_server_paths(url,method,ok):
    m=load()
    assert m.allowed(method,url)==ok


def test_setup_isolated_and_bounded(tmp_path):
    m=load()
    repo=Path(__file__).parents[1]
    target=tmp_path/"studio"
    src=m.prepare(repo,target)
    assert (src/"apps/ops_console/backend/api.py").exists()
    assert (src/".env").read_bytes()==(repo/".env.example").read_bytes()
    assert not (src/"apps/ops_console/backend/.runtime").exists()
    assert not (src/"tests").exists()
    assert m.prepare(repo,target)==src
    (src/"apps/ops_console/backend/api.py").write_text("changed")
    with pytest.raises(ValueError):
        m.prepare(repo,target)
