"""Contract tests for the Flash-18 console. Run with the bundled Python 3.11."""
import atexit
import logging
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

if __name__ == "__main__":
    ROOT = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(ROOT))
    os.environ["BEEBRIDGE_LOCAL_ONLY"] = "true"
    os.environ["HF_HUB_OFFLINE"] = "1"
    _test_home = tempfile.TemporaryDirectory(prefix="beebridge-checks-")
    os.environ["JIUWENSWARM_DATA_DIR"] = _test_home.name
    atexit.register(logging.shutdown)

from packages.openjiuwen_legacy_mcp import desktop_flow as flow, desktop_form, desktop_money, desktop_dependencies
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_target import WindowLease, WindowRefused
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile
from packages.openjiuwen_legacy_mcp.ui_profile_adapter import _known_ledger_columns
from packages.openjiuwen_legacy_mcp.user_settings import load_user_settings


class ApprovalPolicy(unittest.TestCase):
    def test_ceiling_and_stricter_local_policy(self):
        self.assertEqual(PolicyEngine(60000).evaluate("erp.create_order", 50000), "ask")
        self.assertEqual(PolicyEngine().evaluate("erp.create_order", 49999.99), "allow")
        self.assertEqual(PolicyEngine(1000).evaluate("erp.create_order", 1000), "ask")
        self.assertEqual(PolicyEngine(0).evaluate("erp.create_order", 1), "deny")

    def test_legacy_settings_preserve_unrelated_options(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "user_settings.json"
            path.write_text('{"developer_mode":true,"high_amount_threshold":90000}',encoding="utf8")
            settings = load_user_settings(Path(td))
            self.assertTrue(settings.developer_mode)
            self.assertEqual(settings.high_amount_threshold, 50000)
            self.assertIn("90000",path.read_text("utf8"))

    def test_line_amounts_and_document_numbers(self):
        self.assertTrue(desktop_money.risk_reason({"1行金额":"30000","2行金额":"20000"},60000))
        self.assertTrue(desktop_money.risk_reason({"金额":"50000.01"},50000))
        self.assertIsNone(desktop_money.risk_reason({"订单号":"99999999","金额":"49999.99"},50000))


class RevealedInputs(unittest.TestCase):
    def setUp(self):
        self.params = {"支付渠道":"银行", "银行流水":"000701203"}
        self.button = NS(text="保存单据", parent_id="panel")
        self.form = NS(original={"1":"银行","2":"000701203"}, approved={"1":"银行","2":"000701203"},
                       keys={"1":"支付渠道","2":"银行流水"}, labels={"1":"支付渠道","2":"银行流水"},
                       shape={k:{"parent_id":"panel", "class_name":v, "read_only":False}
                              for k, v in [("1","ComboBox"),("2","Edit")]})

    def test_revealed_fields_match_original_dependent_request(self):
        plan = desktop_dependencies.Plan("panel", self.button, "outside", self.params, {"银行流水"}, {}, None)
        self.assertEqual(desktop_dependencies.revealed_content(self.form, self.params, self.button),
                         plan.content_digest())

    def test_changed_input_or_uncovered_field_does_not_match(self):
        reveal = desktop_dependencies.revealed_content
        self.form.approved["2"] = "000701204"
        self.assertIsNone(reveal(self.form, self.params | {"银行流水":"000701204"}, self.button))
        self.form.approved["2"] = "000701203"
        self.form.original["3"] = "unexpected"
        self.form.shape["3"] = {"read_only":False, "parent_id":"panel", "class_name":"Edit"}
        self.assertIsNone(reveal(self.form, self.params, self.button))


class WindowScope(unittest.TestCase):
    def root(self, others=(), parent_handle=11):
        main, sub = '发运单 A [QA01]', '承运登记 A [QA01]'
        windows = [(11,main,None),(12,sub,None),*others]
        be = NS(window_binding='test',window_process_id=lambda h:15, window_usable=lambda h:True,
                owner_handle=lambda h:parent_handle,matching_windows=lambda pat:[w for w in windows if re.search(pat,w[1])])
        child=WindowLease(be,'^'+re.escape(sub)+'$',12,15,sub)
        parent=WindowLease(be,'^(发运单|承运登记) A '+re.escape('[QA01]')+'$',11,15,main)
        token=flow.bound_step.set((child,''))
        try:
            with flow.verified_owners(NS(stack=[parent,child])):
                return flow.registered_root(be,15,sub,NS(window_binding='test'))
        finally:
            flow.bound_step.reset(token)

    def test_known_child_is_not_a_second_parent(self):
        self.assertEqual(self.root(), '发运单 A [QA01]')

    def test_wrong_owner_and_same_title_still_block(self):
        with self.assertRaises(WindowRefused):
            self.root(parent_handle=99)
        with self.assertRaises(WindowRefused):
            self.root([(15,"发运单 A [QA01]",None)])

    def read_tabs(self, mutate=None, loaded=3, **options):
        root=Node('51','SysTabControl32','',(0,0,1,1),screen_bbox=(0,0,740,430),native_id='1')
        labels=['基本信息','交付','结算']
        tabs=[Node(f'uia:unbound:{i}','UIA:TabItem',name,(0,0,0,0),screen_bbox=(1+i*195,3,192,45),
                   parent_id='uia:1',read_only=True,evidence_role='unverified') for i,name in enumerate(labels)]
        if mutate:
            mutate(tabs)
        with patch.object(desktop_form.tabs,'read_pages',return_value=(labels[loaded-1],dict.fromkeys(labels[:loaded],{}),3)):
            return desktop_form._read(NS(),42,[root,*tabs],None,lambda *_:{}, **options)

    def test_lazy_contract_only_allows_navigation_from_confirmed_page(self):
        with self.assertRaises(WindowRefused):
            self.read_tabs(loaded=2)
        shapes, values, _ = self.read_tabs(loaded=2, navigation_from="交付")
        self.assertEqual(len(shapes),4)
        self.assertFalse(values)
        with self.assertRaises(WindowRefused):
            self.read_tabs(loaded=2, navigation_from="基本信息")
        with self.assertRaises(WindowRefused):
            self.read_tabs(lambda t:setattr(t[2],"text","交付"), loaded=2, navigation_from="交付")
        blocked = desktop_form.tabs._plan({"基本信息":{},"交付":{}}, "交付", 3, {}, "保存合同")
        self.assertTrue(blocked.blocked)

    def test_proven_tab_headers_are_frozen_not_editable(self):
        shapes,values,labels=self.read_tabs()
        self.assertEqual(len(shapes),4)
        self.assertFalse(values)
        self.assertFalse(labels)

    def test_untrusted_labels_ownership_and_control_types_still_stop(self):
        for key,value in [('parent_id','uia:wrong'),('read_only',False),('text','未知'),
                          ('class_name','UIA:Edit'),('screen_bbox',(600,0,250,50))]:
            with self.subTest(key=key), self.assertRaises(WindowRefused):
                self.read_tabs(lambda t:setattr(t[0],key,value))


class WebReference(unittest.TestCase):
    def test_declared_order_number_cannot_be_disguised_by_another_key(self):
        from packages.openjiuwen_legacy_mcp import intent
        fields=[NS(key="ticket_no",label="单号",field_type="text")]
        self.assertEqual(intent.web_reference("",fields,{"ticket_no":"000123"}),"000123")
        self.assertEqual(intent.web_reference("000123",fields,{"ticket_no":"000123"}),"000123")
        with self.assertRaises(ValueError):
            intent.web_reference("new-key", fields, {"ticket_no":"000123"})

    def test_ambiguous_numbers_and_non_identifiers(self):
        from packages.openjiuwen_legacy_mcp import intent
        fields=[NS(key="customer_id",label="客户编号",field_type="text")]
        self.assertEqual(intent.web_reference("QA-2",fields,{"customer_id":"000123"}),"QA-2")
        self.assertEqual(intent.web_reference("",fields,{"customer_id":"000123"}),"")
        fields.extend([NS(key="a",label="单号",field_type="text"),NS(key="b",label="业务单号",field_type="text")])
        with self.assertRaises(ValueError):
            intent.web_reference("BB-1",fields,{"a":"BB-1","b":"BB-2"})


class LedgerMapping(unittest.TestCase):
    def test_standard_profile_includes_required_record_id(self):
        profile=TargetSystemProfile.model_construct()
        self.assertTrue(_known_ledger_columns(profile,profile.list_columns))
        self.assertFalse(_known_ledger_columns(profile,["AliasKey","Entity","Amount","SecondaryID","Status"]))
        self.assertFalse(_known_ledger_columns(profile,["ID","AliasKey","Entity","Amount","Amount","Status"]))


if __name__=="__main__":
    unittest.main()
