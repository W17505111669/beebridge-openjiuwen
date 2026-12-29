"""Closed grammar for user-taught screens. No paths, selectors, or expressions."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
import re
import unicodedata

from packages.openjiuwen_legacy_mcp import desktop_money, intent
from packages.openjiuwen_legacy_mcp.field_binding import sensitive_label
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine


def need(ok, reason="INVALID"):
    if not ok:
        raise ValueError(reason)


def norm(s):
    return " ".join(unicodedata.normalize("NFKC", s).casefold().split())


def reference_label(label):
    # Entity identifiers only. An arbitrary alias, price or quantity cannot match.
    return bool(re.fullmatch(
        r"(?:member|employee|staff|person|customer|student|record|ticket|order|item|product|asset|supplier)"
        r" (?:number|id|code)|(?:会员|员工|学生|客户|记录|物料|订单|资产)编号",norm(label)))


def risk(s):
    name = norm(s)
    # Stock quantity and unit price go through the amount policy below,
    # even if the operator changes their display name.
    number = re.fullmatch(
        r"([\w .\[\]-]{0,48}?)(?:\b(?:unit[ _-]?)?(?:quantity|qty|price)|数量|件数|单价)(?:[ _#-]*\[?\d+\]?)?[ :：*]*",name)
    ordinary_number = number and not sensitive_label(number[1].strip())
    return (not ordinary_number and sensitive_label(name)) or bool(re.search(
        r"clear all|clearall|清空|重置|reset|approve|payment|payroll|salary|\bpay\b|bank|delete|remove|login|password|transfer|refund|"
        r"authorization|credit card|ssn|invoice payment|submit payment|充值|登录|放款|转账|"
        r"工资|薪酬|删除|注销|同意|批准|作废|冲销|执行付款|收款|打款|密钥|发薪|资金|汇款", name))


def valid(s, length=120):
    return (type(s) is str and s.isprintable() and 0 < len(s) <= length and s == s.strip()
            and not risk(s) and s[0] not in "=+@-")


def translated_save(caption):
    return bool(re.fullmatch(
        r"(?:ذخیره|ثبت)(?: در (?:فهرست|دفترچه|لیست|سوابق|دفتر)(?: (?:تلفن|مخاطبین|آدرس))?)?"
        r"|حفظ|تسجيل|שמור", caption))


def button(label, role):
    caption = norm(label).strip(" &+…:：.›»✓✔💾")
    if role=="page":
        return caption in {"next page","下一页","下页"} and not risk(label)
    if role=="lookup":
        return not risk(label) and bool(re.fullmatch(
            r"(?:view|show|list|browse|refresh) (?:all )?(?:records?|entries|history|register|ledger|details|list)"
            r"|(?:查看|显示|刷新)(?:全部)?(?:记录|列表|明细|台账|历史)",caption))
    if role not in ("save","open"):
        return False
    # Whole translated save phrases. No joining verbs or arbitrary suffixes.
    if role=="save" and translated_save(caption):
        return True
    # Whole, single verbs only. Translated prose or conjunctions still
    # require a human. The operator separately declares the action type.
    if role=="open" and caption in {
            "nouveau","nouvelle","ajouter","nuevo","nueva","añadir","agregar",
            "neu","hinzufügen","novo","adicionar","nuovo","aggiungi","nieuw",
            "nowy","ekle","yeni","добавить","新規","추가"}:
        return True
    if role=="save" and caption in {
            "enregistrer","ajouter","guardar","registrar","añadir","agregar",
            "speichern","hinzufügen","salvar","inserir","adicionar","salva","aggiungi",
            "opslaan","zapisz","kaydet","ekle","сохранить","добавить","保存する","저장"}:
        return True
    # A tentative "Add" means navigation only on an unedited screen. After
    # fields are present it can only be taught as the single commit.
    verbs = (r"new|open|next|continue|add|create|register|show|insert|edit form|新增|新建|下一步|打开|添加|录入"
             if role == "open" else
             r"add|create|save|insert|submit|register|record|store|confirm|book|ok|保存|新增|添加|提交|登记|确定|入库")
    noun = (r"row|line|entry|record|form|page|item|product|material|inventory|stock|part|asset|"
            r"employee|member|person|staff|contact|student|customer|client|supplier|book|task|"
            r"document|order|details|data|changes|vehicle|equipment|event|meeting|appointment|"
            r"address|user|note|article|registration|information")
    suffix = (rf"(?: (?:a |an |the |this |your )?(?:new )?(?:{noun})|"
              r"(?:记录|信息|单据|数据|条目|档案|物料|库存|商品|产品|客户|人员|联系人|员工|行|明细|表单))?")
    return (not risk(label) and bool(re.fullmatch(r"(?:"+verbs+r")"+suffix,caption)))


def fields_of(steps):
    return [s for s in steps if s["role"]=="field"]


def control(screen, key):
    matches = [c for c in screen["controls"] if c["id"] == key]
    need(len(matches)==1 and matches[0]["enabled"] is True, "TARGET_CHANGED")
    return matches[0]


def identify(c, role, name, value):
    need(type(name) is str and type(value) is str and c["enabled"] is True and not risk(c["label"]),"POLICY")
    kind = c["kind"]
    if role=="field":
        need(kind in {"text","select","check"} and valid(name,40) and valid(value))
        if kind=="text" and (c.get("contact_only") or re.fullmatch(
                r"(?:(?:txt|textbox|label|lbl)[ _-]?)?e[- ]?mail(?:[ _]?address)?[ *:：]*(?:\[\d+\])?",norm(c["label"]))):
            need(bool(re.fullmatch(r"[a-zA-Z0-9._-]{1,48}@example\.invalid",value)),"POLICY")
        need(norm(name) not in {"__proto__","prototype","constructor"})
        if kind=="select":
            need(c["options"].count(value)==1)
        if kind=="check":
            need(value in ("true","false"))
    else:
        need(role in ("open","save") and kind=="button" and value==name=="" and button(c["label"],role),"POLICY")
    result=dict(id=c["id"], label=c["label"], kind=kind, options=c["options"], role=role,name=name)
    if c.get("contact_only"):
        need(c["contact_only"] is True and role=="field" and kind=="text","POLICY")
        result["contact_only"]=True
    if "cell" in c:
        cell=c["cell"]
        need(kind=="text" and type(cell) is dict and set(cell)=={"row","column","header"} and
             all(type(cell[k]) is int and 0<cell[k]<=64 for k in ("row","column"))
             and valid(cell["header"],120),"POLICY")
        result["cell"]=dict(cell)
    return result


def validate(steps, sample, limit, tool):
    need(0 < len(steps)<=12)
    fields = fields_of(steps)
    names = [s["name"] for s in fields]
    need(len(fields)<=10 and len({norm(k) for k in names})==len(names))
    need(len({s["id"] for s in steps})==len(steps))
    need(set(sample)==set(names) and sum(s["role"]=="save" for s in steps)<=1)
    need(all(s["role"]!="save" for s in steps[:-1]))
    amount=Decimal(0)
    quantities=[]
    prices=[]
    for s in steps:
        value=sample[s["name"]] if s["role"]=="field" else ""
        if "cua" in s:
            need(s["cua"] is True and s["role"]=="field" and s["kind"]=="text" and
                 "cell" not in s and tool.startswith("desktop.auto."),"POLICY")
        if "commit_cua" in s:
            need(s["commit_cua"] is True and s["role"]=="save" and s["kind"]=="button"
                 and tool.startswith("desktop.auto."),"POLICY")
        if "identifier_column" in s:
            need(s.get("cua") is True and reference_label(s["label"]) and
                 norm(s["identifier_column"])==norm(s["label"])==norm(s["name"])
                 and type(value) is str and re.fullmatch(r"[0-9]{1,12}",value),"POLICY")
        need(identify({**s,"enabled":True},s["role"],s["name"],value)=={k:v for k,v in s.items() if k not in ("shape","cua","commit_cua","identifier_column")})
        if not value:
            continue
        # Target captions still count after a user renames a field.
        label=norm(s["label"]+" "+s["name"])
        monetary=re.search(r"price|cost|total|value|rate|balance|fee|价|合计|余额|费用|单价|总额", label)
        count=re.search(r"qty|quantity|units|count|数量|件数",label)
        numeric=re.fullmatch(r"[0-9]{1,12}(\.[0-9]{1,4})?",value)
        if re.fullmatch(r"(?:(?:usd|eur|cny|rmb)\s*)?[¥£€$]?\s*[\d.,]+(?:e[+-]?\d+)?(?:\s*(?:usd|eur|cny|rmb|元))?",norm(value)):
            need(numeric,"POLICY")
        if monetary or count:
            need(numeric,"POLICY")
        if numeric:
            number=Decimal(value)
            # Treat an unlabelled number conservatively. A user alias cannot
            # lower the amount attributed to an original control.
            if "identifier_column" not in s or monetary or count:
                amount+=number
            if monetary:
                prices.append(number)
            if count:
                quantities.append(number)
    if prices and quantities:
        amount=max(amount,sum(prices)*sum(quantities))
    need(not desktop_money.risk_reason(sample,limit),"POLICY")
    for s in fields:
        need(not desktop_money.risk_reason({s["label"]:sample[s["name"]]},limit),"POLICY")
    decision=PolicyEngine(limit).evaluate(tool,amount=float(amount))
    need(intent.gate(decision,bound=False)=="ALLOW","POLICY")


def get_table(screen, table_id):
    tables=[t for t in screen["tables"] if t["id"]==table_id]
    need(len(tables)==1 and tables[0]["complete"] is True,"INCOMPLETE")
    t=tables[0]
    need(len(t["rows"])<=2000 and len(t["headers"])<=64,"INCOMPLETE")
    need(all(len(row)==len(t["headers"]) and all(type(cell) is str for cell in row)
             for row in t["rows"]),"INCOMPLETE")
    return t


def shape(screen):
    need(not risk(screen["title"]),"POLICY")
    controls=[]
    for c in screen["controls"]:
        if c["kind"]!="button" and c["value"] and risk(c["label"]):
            raise ValueError("POLICY")
        identity=[c["id"],c["label"],c["kind"],c["enabled"],c["options"]]
        if "cell" in c:
            identity.append(c["cell"])
        controls.append(identity)
    return intent.digest([screen["title"],controls])


def counts(table):
    return Counter(tuple(row) for row in table["rows"])


def delta(before,after):
    if before["headers"]:
        need(before["headers"]==after["headers"],"TARGET_CHANGED")
    old,new=counts(before),counts(after)
    need(sum(new.values())==sum(old.values())+1 and not old-new,"MISMATCH")
    return list(next(iter(new-old)))


def mapping(before,after,steps,sample,ref,columns):
    fields=fields_of(steps)
    need(type(columns) is list and len(fields)==len(columns) and type(ref) is int and 0<=ref<len(fields))
    need(fields[ref]["kind"]=="text" and valid(sample[fields[ref]["name"]],64))
    row=delta(before,after)
    need(len({norm(v) for v in sample.values()})==len(sample),"AMBIGUOUS")
    need(all(type(i) is int and 0<=i<len(row) for i in columns))
    rules=[]
    for i in sorted(set(columns)):
        cell=row[i]
        keys=[s["name"] for s,c in zip(fields,columns,strict=True) if c==i]
        if len(keys)==1:
            need(cell==sample[keys[0]],"MISMATCH")
            rules.append(dict(column=i,parts=["",""],keys=keys))
            continue
        # Joined labels in older list boxes need an invertible grammar.
        parts=[]
        pos=0
        for k in keys:
            need(cell.count(sample[k])==1,"AMBIGUOUS")
        keys.sort(key=lambda k:cell.index(sample[k]))
        for k in keys:
            start=cell.index(sample[k])
            need(start>=pos,"AMBIGUOUS")
            sep=cell[pos:start]
            need(not parts or (sep.strip() and re.search(r"[^\w\s]",sep)),"AMBIGUOUS")
            parts.append(sep)
            pos=start+len(sample[k])
        parts.append(cell[pos:])
        rules.append(dict(column=i,parts=parts,keys=keys))
    plan=dict(steps=steps,table=after["id"],columns=columns,reference=ref,rules=rules,
              headers=after["headers"],key=fields[ref]["name"])
    need(decode(plan,row)==sample,"MISMATCH")
    return plan


def decode(plan,row):
    values={}
    for rule in plan["rules"]:
        parts=rule["parts"]
        raw=row[rule["column"]]
        need(raw.startswith(parts[0]) and raw.endswith(parts[-1]),"MISMATCH")
        raw=raw[len(parts[0]):len(raw)-len(parts[-1])]
        for i,k in enumerate(rule["keys"]):
            if i==len(rule["keys"])-1:
                val=raw
            else:
                sep=parts[i+1]
                need(raw.count(sep)==1,"AMBIGUOUS")
                val,raw=raw.split(sep)
            need(bool(val.strip()),"MISMATCH")
            values[k]=val
    return values


def index(plan, table):
    need(plan["headers"]==table["headers"] or (not table["headers"] and not table["rows"]),"TARGET_CHANGED")
    seen={}
    for row in table["rows"]:
        values=decode(plan,row)
        key=norm(values[plan["key"]])
        need(key not in seen,"AMBIGUOUS")
        seen[key]=values
    return seen
