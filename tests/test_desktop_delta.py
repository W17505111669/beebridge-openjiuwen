from packages.openjiuwen_legacy_mcp.desktop_delta import classify


def test_only_passive_echoes_may_grow():
    base = {"1":dict(class_name="Edit",parent_id="0",visible=True),
            "2":dict(class_name="Static",text="Item\tCode",visible=True,parent_id="0",evidence_role="")}
    def delta(**kw):
        return classify(base, base | {"2":base["2"] | kw}, {"1":"Amber","3":"Blue"}, {"1","3"})
    assert delta(text="Item\tCode\nAmber\tBlue")["safe"]
    assert not delta(text="Item\tCode\nAmber\tOther")["safe"]
    assert not delta(text="Item\tCode\nAmber\tBlue",parent_id="1")["safe"]
    assert not delta(text="Item\tCode\nAmber\tBlue",evidence_role="tabular")["safe"]
    assert not delta(text="Item\tCode\nAmber\tBlue\nAmber\tBlue")["safe"]
    assert not delta(text="保存成功")["safe"]
    assert classify(base,base|{"4":base["1"]},{},set())["kind"] == "new_input"
    assert not classify(base,{"1":base["1"]},{},set())["safe"]
