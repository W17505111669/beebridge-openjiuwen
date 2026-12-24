import pytest
from packages.openjiuwen_legacy_mcp.profile_generator import business_entry

def test_query_roundtrip():
    assert business_entry("http://localhost/tenant?team=qa&team=dev#form") == "/tenant?team=qa&team=dev"
    assert business_entry("http://localhost/a") == "/a"
    with pytest.raises(ValueError):
        business_entry("http://localhost/tenant?token=temporary")

def test_query_does_not_change_the_write_or_list_path():
    from packages.openjiuwen_legacy_mcp.profile_generator import build_profile_from_dom_info
    def make(group):
        return build_profile_from_dom_info(
            target_url="http://localhost/dept/form?team=" + group + "&tag=a%20b&tag=b",
            dom_info={"forms": [{"action": "./save?submit=go"}], "elements": []},
        )
    qa, dev = make("qa"), make("dev")
    assert qa.profile_id != dev.profile_id
    assert qa.entry_path == "/dept/form?team=qa&tag=a%20b&tag=b"
    assert qa.list_path == "/dept/ledger.html"
    assert qa.write_endpoint_paths == ["/dept/save"]
