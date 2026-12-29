"""Acceptance rules for Excel → registered desktop applications."""
from pathlib import Path
import sys
import unittest
from io import BytesIO
from types import SimpleNamespace as NS

from openpyxl import Workbook, load_workbook
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from packages.openjiuwen_legacy_mcp import desktop_sheet as sheet


def example(*rows, hidden=()):
    book=Workbook()
    w=book.active
    w.title="本月运费"
    w.append(["12 月对账"])
    w.append(["外部单号","网点","含税金额","商家","附注"])
    for index, (ref,value) in enumerate(rows,3):
        w.append([ref,"华中",value,"海运", "无需填报"])
        w.row_dimensions[index].hidden=index in hidden
    f=BytesIO()
    book.save(f)
    book.close()
    return f.getvalue()


class ExcelDesktop(unittest.TestCase):
    fields={"结算单号":"外部单号","站点":"网点","本次付款":"含税金额","承运商":"商家"}

    def preview(self,raw,**changes):
        options=dict(worksheet="本月运费",header_row=2,include_hidden=False,mapping=self.fields,
                     reference="外部单号",amount="含税金额",threshold=50000)
        return sheet.rows(raw,**(options|changes))

    def test_columns_hidden_and_source_row(self):
        data=example(("00017",12),("00018","200"),hidden=(4,))
        self.assertEqual(sheet.describe(data,"",2)["headers"],["外部单号","网点","含税金额","商家","附注"])
        a,b=self.preview(data)
        self.assertEqual((a["row"],a["ref"],b["state"]),(3,"00017","EXCLUDED"))
        self.assertEqual(self.preview(data,include_hidden=True)[1]["ref"],"00018")
        self.assertNotIn("附注",a["params"])

    def test_amount_boundary_also_for_nonstandard_destination(self):
        data=example(("0001","49999.99"),("0002",50000),("0003","50000.01"))
        mapping={"工单号":"外部单号","自定义值":"含税金额"}
        self.assertEqual([r["state"] for r in self.preview(data,mapping=mapping,threshold=70000)],
                         ["READY","HIGH","HIGH"])
        self.assertEqual(self.preview(data,threshold=100)[0]["state"],"HIGH")
        self.assertEqual(self.preview(data,amount="",mapping=mapping)[1]["state"],"HIGH")

    def test_two_equal_numbers_reuse_different_content_blocks_whole_group(self):
        data=example(("001","30.00"),("001",30),("002","12"),("002","14"),("003","4"),("003","=2+2"))
        r=self.preview(data)
        self.assertEqual([x["state"] for x in r],["READY","DUPLICATE","CONFLICT","CONFLICT","CONFLICT","INVALID"])
        self.assertEqual(r[1]["first"],3)

    def test_no_formulas_or_ambiguous_references(self):
        r=self.preview(example(("=2+3",5),(None,120),("00","1.234"),("X", "=1+3")))
        self.assertEqual([x["state"] for x in r],["INVALID"]*4)
        with self.assertRaises(sheet.SheetError):
            self.preview(example(("A",123)),mapping={"结算单号":"商家","承运商":"商家"})
        with self.assertRaises(sheet.SheetError):
            self.preview(example(("A",123)),worksheet="未配置")

    def test_form_schema_excludes_unsafe_or_read_only_controls(self):
        def c(name,kind="Edit",action="set_text"):
            return NS(control_type=kind,control_name=name,field_key=name,action=action,
                      options=[],high_risk=False,class_name=kind)
        p=NS(controls=[c("单号"),c("公司"),c("密码"),c("状态",action="read_text"),c("保存","Button","click")],
             high_risk_actions=[],window_binding="X")
        self.assertEqual([x["key"] for x in sheet.fields(p)],["单号","公司"])
        self.assertEqual(sheet.receipt(p),"保存")
        p.controls.append(c("提交单据","Button","click"))
        self.assertFalse(sheet.receipt(p))

    def test_skipping_the_source_amount_cannot_remove_approval(self):
        values=self.preview(example(("A","50000")),mapping={"结算单号":"外部单号"},amount="")
        self.assertEqual(values[0]["state"],"HIGH")
        self.assertEqual(values[0]["amount"],"50000.00")

    def test_export_never_interprets_sheet_values_as_formulas(self):
        result=sheet.workbook(["业务单号","SKU"],[["000008","=2+3"]],"结果")
        with BytesIO(result) as src:
            wb=load_workbook(src)
            self.assertEqual(wb.active['A2'].value,"000008")
            self.assertEqual(wb.active['B2'].data_type,"s")
            wb.close()

    def test_numeric_ids_with_padding_keep_visible_zeroes(self):
        raw=example((17,1))
        book=load_workbook(BytesIO(raw))
        book.active["A3"].number_format="000000"
        data=BytesIO()
        book.save(data)
        book.close()
        self.assertEqual(self.preview(data.getvalue())[0]["ref"],"000017")

    def test_target_and_threshold_are_bound_to_preview(self):
        from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
        p=NS(window_binding="bound",model_dump=lambda **kw:{"id":"desk"})
        w=NS(pid=12,hwnd=303,title="T")
        c=dict(window=[12,303,"T"],threshold=50000,profile_hash=sheet.intent.digest({"id":"desk"}))
        sheet.check_target(c,p,w,50000)
        for changed in (dict(window=[12,304,"T"]),dict(window=[11,303,"T"]),dict(threshold=30000),dict(profile_hash="stale")):
            with self.assertRaises(WindowRefused):
                sheet.check_target(c|changed,p,w,50000)


if __name__=="__main__":
    unittest.main()
