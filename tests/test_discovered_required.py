from packages.openjiuwen_legacy_mcp.profile_generator import _build_custom_fields

def test_nonfirst_radio_can_require_group():
    fields = _build_custom_fields([
        dict(type="text",name="product",css_selector="#p",required=True),
        dict(type="radio",name="dept",explicit_value="d1",required=False),
        dict(type="radio",name="dept",explicit_value="d2",required=True),
        dict(type="text",name="note",css_selector="#n")])
    assert {f.key:f.required for f in fields} == {"product":True,"dept":True,"note":False}
