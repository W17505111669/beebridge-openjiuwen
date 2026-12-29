"""D1.2: assigning names is not permission to change a target."""
import pytest
from packages.openjiuwen_legacy_mcp.field_binding import Bindings, Refused, Sheet


def sample(**changes):
    base = dict(profile_id="dispatch", pattern="^Dispatch$", title="Dispatch",
                application="program:station.exe", instance="one", profile_hash="reviewed",
                controls=[
                    dict(key="A", label="发运单号", role="input", kind="edit", detail="", box=[.4,.1,.2,.2]),
                    dict(key="B", label="收货人", role="input", kind="edit", detail="", box=[.4,.3,.2,.2]),
                    dict(key="Q", label="历史", role="readonly", kind="edit", detail="", box=[.1,.6,.7,.3])],
                values={"A": "", "B": ""}, document_key="A", evidence=[], reasons=[])
    return Sheet(**(base | changes))


def test_versioned_mapping_survives_restart_but_not_drift(tmp_path):
    s = sample()
    b = Bindings(tmp_path)
    assert not b.present(s)["version"]
    version = b.save(s, s.fingerprint, "", {"A":"发运编号", "B":"姓名"})["version"]
    reopened = sample(instance="two")
    assert b.present(s)["vision_instance"] != b.present(reopened)["vision_instance"]
    assert Bindings(tmp_path).present(reopened)["version"] == version
    with pytest.raises(Refused, match="BINDING_CONFLICT"):
        b.save(s, s.fingerprint, "", {"A":"原单号", "B":"姓名"})
    changed = sample(profile_hash="replaced")
    view = b.present(changed)
    assert "TEMPLATE_CHANGED" in view["reasons"] and not view["eligible"]
    with pytest.raises(Refused):
        b.save(changed, s.fingerprint, version, {"A":"发运单号", "B":"收货人"})


@pytest.mark.parametrize("bad", [{"A":"x"}, {"A":"x","B":"Ｘ"}, {"A":"x","B":" "},
                                 {"A":"x","B":"y","Q":"覆写"}, {"A":"x","B":"y\n密码"}])
def test_invalid_mapping_never_published(tmp_path, bad):
    b, s = Bindings(tmp_path), sample()
    with pytest.raises(Refused):
        b.save(s, s.fingerprint, "", bad)
    assert b.present(s)["version"] == ""


def test_untrusted_snapshot_stays_read_only_and_private(tmp_path):
    s = sample(values={"A":"secret","B":""}, reasons=["UNSUPPORTED"])
    b = Bindings(tmp_path)
    result = b.save(s, s.fingerprint, "", {"A":"单号","B":"客户"})
    assert "secret" not in str(result) and not result["eligible"]
    assert all("secret" not in p.read_text("utf8") for p in tmp_path.rglob("*.json"))
