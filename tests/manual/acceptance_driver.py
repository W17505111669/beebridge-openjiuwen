"""Independent examiner for the offline 100-order trial, including hard process exits."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3

from order_answer import MAPPING, SHEET, sha, write_csv, write_json

ALIAS = "qa-orders"
BASE = "/api/order-batches"
VICTIM = "000019"
EXIT = {"before": 71, "sent": 72, "verified": 73}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def check_stop(case, code, proof):
    phase, registration, count = {
        "before": ("RESERVED", "AUTHORIZED", 0),
        "sent": ("SENDING", "SENDING", 1),
        "verified": ("VERIFIED", "VERIFIED", 1),
    }[case]
    require(code == EXIT[case] and proof["phase"] == phase and proof["stores"] == registration
            and proof["sends"] == proof["rows"] == count and proof["exports"] == 0,
            f"termination stage mismatch {case}, exit {code}, {proof}")


def check_loss(faults, attempts, queries, frozen):
    for business_id, fault in faults.items():
        if not fault.startswith("LOST_"):
            continue
        sends = [item["at_ns"] for item in attempts if item["idempotency_key"] == business_id]
        require(len(sends) == 1 and frozen.count(business_id) == 1, f"missing freeze or wrong count {business_id}")
        reads = [item["complete"] for item in queries
                 if item["idempotency_key"] == business_id and item["at_ns"] >= sends[0]]
        require(reads and reads[0] is False and True in reads[1:], f"first lookup or recovery missing {business_id}")


def datetime_ns(value):
    delta = datetime.fromisoformat(value) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000


def row_view(row):
    raw = row["raw"]
    order = row.get("order") or {}
    item = {k: row.get(k) or "" for k in (
        "batch_id", "source_row", "run_id", "action_id", "interrupt_id", "business_state",
        "disposition", "reason_code", "erp_id", "receipt_ref", "verified_at", "evidence_ref",
        "received_ref", "receipt_baseline", "submitted_at_ns",
    )}
    item.update({k: raw.get(k) or "" for k in ("business_id", "customer_id", "order_date")})
    item.update(amount_text=raw.get("amount") or "", amount_minor=order.get("amount_minor", ""))
    return item


def preflight_summary(view):
    expected = dict(REQUEST_CREATE=70, NEEDS_APPROVAL=10, EXISTING=5, CONFLICT=5, WAIT_FIRST=5, INVALID=5)
    target = view.get("target_preview") or {}
    require(target.get("complete") is True and target.get("counts") == expected,
            f"preflight did not establish the six expected groups: {target.get('counts')}")
    return dict(preview_id=view["preview_id"], source_sha256=view["source_sha256"], counts=target["counts"])


class Operator:
    """Driver uses only authenticated HTTP endpoints. Read-only target counters check side effects."""

    def __init__(self, client, target, workbook, approver):
        self.client, self.target, self.workbook = client, target, workbook
        self.admin = {"X-API-Key": approver}
        self.decisions, self.freezes, self.exports = [], [], []
        self.bid = ""

    @staticmethod
    def json(response):
        require(response.status_code == 200, f"{response.request.url}: {response.status_code} {response.text[:300]}")
        return response.json()

    def observe_preview(self, view):
        if not self.bid:
            require(not self.target.requests(), "request before start")
            write_json(self.workbook.parent.parent / "preview.json", preflight_summary(view))

    def start(self):
        response = self.client.post(BASE + "/preview", files={"file": ("orders.xlsx", self.workbook.read_bytes())},
                                    data={"mapping": json.dumps(MAPPING), "worksheet": SHEET, "target": ALIAS})
        preview = self.json(response)
        require(preview["source_sha256"] == sha(self.workbook), "content changed on upload")
        self.observe_preview(preview)
        started = self.json(self.client.post(BASE, json={"preview_id": preview["preview_id"]}))
        return started["batch_id"]

    def snapshot(self):
        return self.json(self.client.get(f"{BASE}/{self.bid}"))

    def act(self, snapshot, command, **fields):
        require(command in snapshot["allowed_actions"], f"{command} disabled at {snapshot['state']}")
        payload = dict(revision=snapshot["revision"], **fields)
        return self.json(self.client.post(f"{BASE}/{self.bid}/{command}", json=payload,
                                         headers=self.admin if "reason" in fields else None))

    def reimport(self):
        n = len(self.target.requests())
        require(self.start() == self.bid, "the same preview changed its batch ID")
        return len(self.target.requests()) - n

    def decide(self, row):
        iid = row["interrupt_id"]
        business_id = row["order"]["business_id"]
        prior = sum(r["idempotency_key"] == business_id for r in self.target.requests())
        require(prior == 0, f"{business_id} sent before approval")
        # Source rows 62..71 correspond to data rows 61..70. The operator decides one at a time.
        require(62 <= row["source_row"] <= 71, f"unexpected pending order {business_id}")
        value = "APPROVE" if row["source_row"] <= 67 else "REJECT"
        path = f"/api/approvals/{iid}/resume"
        data = {"decision": value, "approver_id": "QA-Reviewer", "comment": "Synthetic order exercise"}
        if not self.decisions:
            require(self.client.post(path, json=data).status_code == 403, "maker approved their own request")
        result = self.json(self.client.post(path, json=data, headers=self.admin))
        require(result["item"]["status"] == ("APPROVED" if value == "APPROVE" else "REJECTED"), iid)
        require(self.client.post(path, json=data, headers=self.admin).status_code == 409, "double decision accepted")
        self.decisions.append(dict(business_id=business_id, decision=value, interrupt_id=iid,
                                   decided_ns=datetime_ns(result["item"]["resumed_at"]), prior_requests=prior))

    def process(self):
        batches = self.json(self.client.get(BASE))["items"]
        require(len(batches) <= 1, "acceptance requires a new isolated directory")
        self.bid = batches[0]["batch_id"] if batches else self.start()
        for _ in range(40):
            snapshot = self.snapshot()
            state = snapshot["state"]
            if state == "COMPLETED":
                return snapshot
            if state == "FROZEN":
                source = snapshot["current_row"]
                row = next(item for item in snapshot["rows"] if item["source_row"] == source)
                require(row["state"] == "UNVERIFIED", f"unexpected stop {source}: {row['reason_code']}")
                code = row["order"]["business_id"]
                self.freezes.append(code)
                before = len(self.target.requests())
                self.act(snapshot, "reconcile", source_row=source)
                require(len(self.target.requests()) == before, "reconciliation sent a create")
                check = self.snapshot()
                if check["state"] == "FROZEN":
                    require(code in {"000099", "000100"}, f"other unresolved row {code}")
                    self.act(check, "resume", reason=f"QA reviewed {code}, continue unrelated IDs only")
            elif state in {"PAUSED", "RUNNING"}:
                self.act(snapshot, "resume")
            elif state == "AWAITING_APPROVAL":
                pending = [r for r in snapshot["rows"] if r["state"] == "PENDING_APPROVAL"]
                require(pending, "queue waiting without a pending row")
                approvals = self.json(self.client.get("/api/approvals"))["items"]
                require({a["interrupt_id"] for a in approvals} == {r["interrupt_id"] for r in pending},
                        "approval center does not match batch")
                self.decide(pending[0])
            else:
                raise ValueError(f"unhandled batch state {state}")
        raise ValueError("batch did not progress within the bounded number of operator actions")


def read_only(runtime):
    db = (runtime / "web_requests.db").resolve()
    conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return closing(conn)


def read_events(runtime, snapshot):
    with read_only(runtime) as conn:
        events = conn.execute("SELECT * FROM batch_events WHERE batch_id=? ORDER BY revision",
                              (snapshot["batch_id"],)).fetchall()
    require([e["revision"] for e in events] == list(range(1, snapshot["revision"] + 1)), "revision gap")
    source = {r["source_row"]:r for r in snapshot["rows"]}
    timeline = []
    for event in events:
        e = dict(event)
        row = source.get(e["source_row"], {})
        e.update(business_id=(row.get("raw") or {}).get("business_id") or "", business_state=e["state"])
        # A receipt joins to the original readback by evidence reference.
        if e.get("evidence_ref") and e["evidence_ref"] == row.get("evidence_ref"):
            e["receipt_ref"] = row["receipt_ref"]
        timeline.append(e)
    return timeline


def collect_permits(runtime, requests):
    from collections import Counter
    with read_only(runtime) as conn:
        actions = conn.execute("""SELECT k, action_id, consumed_at FROM operation_permits
                               WHERE consumed_at IS NOT NULL""").fetchall()
    spent = {r["action_id"]: json.loads(r["k"]) for r in actions}
    require(len(spent) == len(actions), "reused action ID")
    counts = Counter(key[2] for key in spent.values())
    require(counts["CREATE"] == len(requests), "permit count differs from independent request count")
    for item in requests:
        key = spent.get(item["action_id"])
        require(key and key[2:] == ["CREATE", item["idempotency_key"]], "unbound creation")
    return dict(counts)


def interruption_info(runtime, requests, ledger):
    with read_only(runtime) as conn:
        current = conn.execute("""SELECT r.state, r.source_row, r.batch_id, r.operation_key,
                                  o.state AS registered, o.action_id
                                  FROM batch_rows r JOIN operations o ON o.k=r.operation_key
                                  WHERE r.source_row=20""").fetchone()
        require(current is not None and json.loads(current["operation_key"])[-1] == VICTIM, "wrong test order")
        exports = conn.execute("SELECT count(*) FROM batch_events WHERE state='EXPORTED'").fetchone()[0]
    return dict(phase=current["state"], stores=current["registered"], batch_id=current["batch_id"],
                action_id=current["action_id"], business_id=VICTIM, source_row=current["source_row"],
                sends=sum(r["idempotency_key"] == VICTIM for r in requests),
                rows=sum(r["idempotency_key"] == VICTIM for r in ledger),
                total_requests=len(requests), ledger_size=len(ledger), exports=exports)


def audit_proofs(runtime, snapshot):
    index = {r["source_row"]:r for r in snapshot["rows"]}
    chain = json.loads((runtime / "audit_ledger.json").read_text(encoding="utf8"))
    bundles = {b["bundle_sha256"]:b for b in chain if b.get("tool_name") == "erp.create_order"}
    proofs = []
    for row in index.values():
        if row["state"] != "VERIFIED":
            continue
        n = row["source_row"]
        ref = row["evidence_ref"]
        require(ref in bundles, f"row {n}: missing signed finding")
        b = bundles[ref]
        facts = b["evidence_v2"]
        receipt = facts["evidence_refs"]
        require(b["idempotency_key"] == row["order"]["business_id"] and b["run_id"] == row["run_id"]
                and facts["action_id"] == row["action_id"] and facts["evidence_level"] == "LEDGER"
                and facts["business_state"] == "VERIFIED" and receipt["batch_id"] == snapshot["batch_id"]
                and receipt["source_row"] == row["first_row"] and receipt["erp_id"] == row["erp_id"]
                and row["receipt_ref"] == row["erp_id"], f"row {n}: broken receipt chain")
        proofs.append(dict(source_row=n, action_id=facts["action_id"], run_id=b["run_id"], evidence_ref=ref,
                           rowid=receipt["erp_id"], first_row=row["first_row"], business_id=b["idempotency_key"]))
    return proofs


def record_trial(root, operator, api, snapshot, *, model_calls, extra):
    from collections import Counter
    root.mkdir(parents=True, exist_ok=True)
    source = operator.workbook.parent
    for filename in ("history.json", "faults.json", "expected.csv", "freeze.json"):
        with (root / filename).open("xb") as stream:
            stream.write((source / filename).read_bytes())
    hashes = json.loads((source / "freeze.json").read_text(encoding="utf8"))
    attempts = operator.target.requests()
    queries = operator.target.queries()
    ledger = operator.target.ledger()
    check_loss(json.loads((source/"faults.json").read_text(encoding="utf8")), attempts, queries, operator.freezes)
    timeline = read_events(api.RUNTIME_DIR, snapshot)
    proofs = audit_proofs(api.RUNTIME_DIR, snapshot)
    permits = collect_permits(api.RUNTIME_DIR, attempts)
    require(api.LEDGER.verify_audit_chain() and not api.LEDGER.writes_frozen(), "unsealed audit")
    require(permits.get("VOID_OWNED", 0) == model_calls == 0, "unexpected void or model use")
    require(permits.get("SYNC_TREASURY", 0) == 0, "unexpected treasury")
    # No raw workbook, submitted file bytes, credentials, HTML, or screenshots enter the pack.
    write_json(root / "ledger-after.json", ledger)
    write_json(root / "requests.json", attempts)
    write_json(root / "queries.json", queries)
    write_json(root / "decisions.json", operator.decisions)
    write_json(root / "proofs.json", proofs)
    observed = [row_view(row) for row in snapshot["rows"]]
    write_csv(root / "observed.csv", observed)
    with (root / "events.jsonl").open("x", encoding="utf8", newline="\n") as stream:
        for event in timeline:
            stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":"))+"\n")
    manifest = dict(
        mode="ISOLATED_SIMULATION", alias=snapshot["target"], account=snapshot["account"],
        template=snapshot["template_version"], plan=snapshot["plan_version"], skill=snapshot["skill"],
        policy="policy-v1", threshold_minor=5000000, sheet=SHEET, sample="master §5 rows 1-100",
        batch_id=snapshot["batch_id"], revision=snapshot["revision"], input_before=hashes["input.xlsx"],
        input_after=sha(operator.workbook), permit_counts=permits, model_calls=model_calls,
        export_requests=operator.exports, voids=permits.get("VOID_OWNED", 0), freezes=operator.freezes,
        counts=Counter(r["disposition"] or r["business_state"] for r in observed),
        controls=dict(requests=len(attempts), verified_lines=len(proofs), final_rows=len(ledger),
                      unique_signatures=len({row["evidence_ref"] for row in proofs})),
        excluded=["real ERP not authorized", "no business user signoff", "no production or native Windows"],
    )
    preview = json.loads((source.parent / "preview.json").read_text(encoding="utf8"))
    require(preview["preview_id"] == snapshot["preview_id"], "started with another preview")
    manifest.update(preview=preview, **extra)
    write_json(root / "manifest.json", manifest)
    return manifest
