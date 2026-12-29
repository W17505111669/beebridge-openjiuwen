"""Local inspection of vendor OpenAPI documents. No URL resolution or network I/O."""
from __future__ import annotations

import json
import re

from .desktop_fields import normalized
from .field_binding import sensitive_label


def _require(ok):
    if not ok:
        raise ValueError("unsupported contract")


def parse(text):
    def pairs(entries):
        result = dict(entries)
        _require(len(result)==len(entries))
        return result
    _require(len(text) <= 1_000_000)
    return json.loads(text.removeprefix("\ufeff"),object_pairs_hook=pairs)


def _schema(spec, node):
    for _ in range(8):
        _require(isinstance(node,dict))
        if "$ref" not in node:
            _require(not {"oneOf","anyOf","allOf","not","discriminator"} & node.keys())
            return node
        ref = node["$ref"]
        _require(len(node)==1 and isinstance(ref,str)
                 and re.fullmatch(r"#/components/schemas/[A-Za-z0-9_.-]{1,120}",ref))
        node = spec["components"]["schemas"][ref.rsplit("/",1)[1]]
    raise ValueError("reference chain")


def _record(spec, schema):
    value = _schema(spec,schema)
    _require(value.get("type")=="object" and 0 < len(value["properties"]) <= 64)
    fields = {}
    for key, item in value["properties"].items():
        _require(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}",key) and not sensitive_label(key))
        model = _schema(spec,item)
        _require(model.get("type")=="string" and not model.get("writeOnly")
                 and model.get("format") not in ("password","binary","byte"))
        title = model.get("title",key)
        items = model.get("enum",[])
        _require(isinstance(title,str) and title.isprintable() and 0 < len(title) <= 80
                 and not sensitive_label(title) and isinstance(items,list) and len(items)<=256
                 and all(isinstance(x,str) and x.strip() and x.isprintable() and len(x)<=256 for x in items)
                 and len({x.casefold() for x in items})==len(items))
        fields[key] = (title, tuple(items), bool(model.get("readOnly")))
    return fields


def _parameters(items, write=False):
    _require(isinstance(items,list))
    declared=False
    for item in items:
        _require(isinstance(item,dict) and "$ref" not in item)
        if not item.get("required"):
            continue
        _require(write and item.get("in")=="header" and item.get("name","").lower()=="idempotency-key")
        declared=True
    return declared


def contract(spec,path):
    """Accept only a fixed JSON collection with explicit account and completeness evidence."""
    _require(isinstance(spec,dict) and re.fullmatch(r"3\.[01]\.\d+",spec.get("openapi","")))
    _require(re.fullmatch(r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*/?",path) and len(path)<=256)
    ops=spec["paths"][path]
    _require("$ref" not in ops and not ops["get"].get("deprecated"))
    _parameters(ops.get("parameters",[]))
    _parameters(ops["get"].get("parameters",[]))
    response=ops["get"]["responses"]["200"]
    listing=_schema(spec,response["content"]["application/json"]["schema"])
    props=listing["properties"]
    _require(listing.get("type")=="object" and _schema(spec,props["account"]).get("type")=="string"
             and _schema(spec,props["complete"]).get("type")=="boolean")
    rows=_schema(spec,props["rows"])
    _require(rows.get("type")=="array")
    fields=_record(spec,rows["items"])
    create=False
    try:
        post=ops["post"]
        _require(not post.get("deprecated") and _parameters(post.get("parameters",[]),True))
        body=post["requestBody"]["content"]["application/json"]["schema"]
        writable=_record(spec,body)
        create = writable.keys()==fields.keys() and all(
            not writable[k][2] and not fields[k][2] and writable[k][1]==fields[k][1] for k in fields)
    except (KeyError, TypeError, ValueError, AttributeError):
        create = False  # A readable endpoint may lack a usable write contract.
    return fields, create


def discover(spec,profile):
    _require(isinstance(spec,dict) and re.fullmatch(r"3\.[01]\.\d+",spec.get("openapi",""))
             and isinstance(spec.get("paths"),dict) and len(spec["paths"])<=512)
    editable=[c.control_name for c in profile.controls if c.control_type in ("Edit","ComboBox")
              and c.action=="set_text" and not c.high_risk and not sensitive_label(c.control_name)
              and normalized(c.control_name) not in {"find","search","filter","query","lookup","搜索","查找","筛选","查询"}]
    candidates=[]
    for path,ops in spec["paths"].items():
        if (not isinstance(ops,dict) or "get" not in ops or len(path)>256
                or not re.fullmatch(r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*/?",path)):
            continue
        mapping={}
        fields={}
        create=False
        try:
            fields,create=contract(spec,path)
        except (KeyError,ValueError,TypeError,AttributeError):
            fields, create = {}, False
        for key,(title,_,_) in fields.items():
            matches=[label for label in editable if normalized(label) in {normalized(key),normalized(title)}]
            if len(matches)==1:
                mapping[key]=matches[0]
        compatible=bool(fields and len(set(mapping.values()))==len(mapping)==len(fields)==len(editable))
        candidates.append(dict(path=path,read=bool(fields),create=create and compatible,compatible=compatible,
                               fields=mapping,matched=len(mapping),total=len(fields),
                               choices=sum(bool(values) for _,values,_ in fields.values())))
    return sorted(candidates,key=lambda item:(not item["compatible"],not item["read"],item["path"]))
