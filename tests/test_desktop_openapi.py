"""Vendor documents describe capabilities. They never supply destinations or credentials."""
from types import SimpleNamespace as NS
import json

import httpx
import pytest
from test_desktop_api_priority import service as service
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused


def spec():
    ref={"$ref":"#/components/schemas/Record"}
    row={"type":"object","properties":{"vendor":{"title":"Vendor","type":"string","enum":["East","West"]}}}
    listing={"type":"object","properties":{"account":{"type":"string"},"complete":{"type":"boolean"},
                                           "rows":{"type":"array","items":ref}}}
    return {"openapi":"3.1.0","servers":[{"url":"https://untrusted.invalid"}],
            "components":{"schemas":{"Record":row}},
            "paths":{"/records":{
                "get":{"responses":{"200":{"content":{"application/json":{"schema":listing}}}}},
                "post":{"parameters":[{"in":"header","name":"Idempotency-Key","required":True}],
                        "requestBody":{"content":{"application/json":{"schema":ref}}}}}}}


def profile():
    return NS(controls=[NS(control_name="Vendor",action="set_text",high_risk=False,control_type="ComboBox")])


def test_openapi_discovers_exact_keys_and_does_not_send_to_servers():
    from packages.openjiuwen_legacy_mcp.desktop_openapi import discover
    found,=discover(spec(),profile())
    assert found==dict(path="/records",read=True,create=True,compatible=True,fields={"vendor":"Vendor"},
                       choices=1,matched=1,total=1)
    assert "untrusted" not in json.dumps(found)


@pytest.mark.parametrize("case",["remote","cycle","template","absolute","ambiguous","incomplete","params","numbers","escape"])
def test_unusable_or_ambiguous_document_cannot_activate_connection(case):
    from packages.openjiuwen_legacy_mcp.desktop_openapi import discover
    raw=spec()
    ops=raw["paths"]["/records"]
    props=ops["get"]["responses"]["200"]["content"]["application/json"]["schema"]["properties"]
    if case=="remote":
        props["rows"]["items"]["$ref"]="https://untrusted.invalid/obtain"
    if case=="cycle":
        raw["components"]["schemas"]["Record"]={"$ref":"#/components/schemas/Record"}
    if case in ("template","absolute","escape"):
        name={"template":"/{tenant}/records","absolute":"https://other.invalid","escape":"/../outside"}[case]
        raw["paths"]={name:ops}
    if case=="incomplete":
        del props["complete"]
    if case=="params":
        ops["get"]["parameters"]=[{"in":"query","name":"company","required":True}]
    if case=="numbers":
        raw["components"]["schemas"]["Record"]["properties"]["vendor"]["type"]="number"
    page=profile()
    if case=="ambiguous":
        page.controls*=2
    result=discover(raw,page)
    assert not any(c["compatible"] for c in result)


def test_post_without_an_idempotency_header_is_only_a_read_candidate():
    from packages.openjiuwen_legacy_mcp.desktop_openapi import discover
    raw=spec()
    del raw["paths"]["/records"]["post"]["parameters"]
    found,=discover(raw,profile())
    assert found["read"] and found["compatible"] and not found["create"]


def test_enrolled_document_requires_live_account_read_and_ignores_server_uri(service,monkeypatch):
    s=service
    config=s.settings|{"protocol":"openapi","allow_create":False}
    s.entry.write_text(json.dumps(config))
    def handle(request):
        s.log.append(request)
        assert request.method=="GET" and request.url.host=="127.0.0.1"
        return httpx.Response(200,json=spec() if request.url.path=="/metadata" else s.ledger)
    monkeypatch.setattr(s.api,"_transport",lambda:httpx.MockTransport(handle))
    conn=s.api.connect(s.root,"demo",s.lease)
    assert conn.can_read and not conn.can_create and conn.options("Vendor")==("East","West")
    assert [r.url.path for r in s.log]==["/metadata","/records"]
    s.ledger["account"]="different"
    with pytest.raises(WindowRefused):
        s.api.connect(s.root,"demo",s.lease)


def test_default_endpoint_never_grants_write_when_only_document_describes_create(service,monkeypatch):
    s=service
    s.entry.write_text(json.dumps(s.settings | {"protocol":"openapi","allow_create":True}))
    raw=spec()
    def handle(request):
        assert request.method=="GET"
        return httpx.Response(200,json=raw if request.url.path=="/metadata" else s.ledger)
    monkeypatch.setattr(s.api,"_transport",lambda:httpx.MockTransport(handle))
    assert s.api.connect(s.root,"demo",s.lease).can_create
    del raw["paths"]["/records"]["post"]
    with pytest.raises(WindowRefused):
        s.api.connect(s.root,"demo",s.lease)
