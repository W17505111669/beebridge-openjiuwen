from concurrent.futures import ThreadPoolExecutor
from apps.ops_console.backend.write_registry import claim, digest, finish

def test_same_order(tmp_path):
    path = tmp_path/"orders.db"
    def hit(_):
        return claim(path,"write:qa","ORD",{"product":"A"})[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(hit,range(2))) == ["BUSY","NEW"]
    finish(path,"write:qa","ORD",{"status":"POSTED","run_id":"r1","screenshot_b64":"omit"})
    flag,result = claim(path,"write:qa","ORD",{"product":"A"})
    assert (flag,result) == ("REPLAY",{"run_id":"r1","status":"POSTED"})
    assert claim(path,"write:qa","ORD",{"product":"B"})[0] == "CONFLICT"
    assert claim(path,"other","ORD",{"product":"A"})[0] == "NEW"

def test_unknown_must_not_retry(tmp_path):
    path = tmp_path/"orders.db"
    claim(path,"a","k",{})
    finish(path,"a","k",{"status":"UNVERIFIED"})
    assert claim(path,"a","k",{})[0] == "REVIEW"

def test_pending_reuse(tmp_path):
    db = tmp_path/"pending.db"
    assert claim(db,"approval:qa","K",{},root_run_id="r")[0] == "NEW"
    finish(db,"approval:qa","K",{"status":"PENDING_APPROVAL","interrupt_id":"I"})
    assert claim(db,"approval:qa","K",{}) == ("REPLAY",{"status":"PENDING_APPROVAL","interrupt_id":"I"})
    assert claim(db,"write:qa","K",{})[0] == "REPLAY"
    assert claim(db,"write:qa","K",{},resume_id="I")[0] != "NEW"
    assert claim(db,"decision:wrong","I",{},pending_order=("qa","K",digest({})))[0] == "NOT_READY"
    assert claim(db,"decision:r","I",{},pending_order=("qa","K",digest({})))[0] == "NEW"
    finish(db,"decision:r","I",{"status":"APPROVED"})
    assert claim(db,"write:qa","K",{},resume_id="I")[0] == "NEW"
    assert claim(db,"write:qa","K",{},resume_id="I")[0] != "NEW"
