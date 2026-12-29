"""Desktop approval checks using the same field names as desktop discovery."""
import pytest

from packages.openjiuwen_legacy_mcp.desktop_money import risk_reason


@pytest.mark.parametrize(("params", "total"), [
    ({"1行服务金额": "25000", "1行运输金额": "25000"}, "50000"),
    ({"1行服务金额": 35000, "1行运输金额": 25000, "2行服务金额": "874.50", "2行运输金额": 75}, "60949.50"),
    ({"1行服务金额": 13000, "1行运输金额": 13000, "2行服务金额": 13000, "2行运输金额": 13000}, "52000"),
    ({"第1行金额": "24,999.99", "第1行金额#2": "¥25,000.01"}, "50000"),
    ({"row 4 service fee": 21000, "row_4_shipping_charge": -29000}, "50000"),
    ({"1行数量": 2, "1行单价": 15000, "1行运费": 20000, "1行小计": 30000}, "50000"),
    ({"1行小计": 25000, "2行小计": 25000}, "50000"),
    ({"1行服务小计": 28000, "1行运输小计": 22000}, "50000"),
    ({"amount_1": 24000, "amount_2": 26000}, "50000"),
])
def test_independent_charges_reach_threshold(params, total):
    reason = risk_reason(params, 50_000)
    assert reason and total in reason.partition("达到")[0].replace(",", "")
    assert risk_reason(params, 61_000) == reason  # A local override cannot raise the 50,000 ceiling.


def test_one_cent_below_threshold():
    assert risk_reason({"1行服务金额": "24999.99", "1行运输金额": 25000}, 50_000) is None


@pytest.mark.parametrize("label", [
    "本次付款", "结算款", "付款金额", "实付款", "本次支付", "运费（元）", "运输费", "手续费",
    "应付账款", "金额（含税）", "实付金额（人民币元）", "Amount Paid", "Price (incl. tax)",
    "采购（金额）", "应付款项", "仓储费", "保险费", "劳务费", "支付款项", "payment due",
    "Payment", "current_payment", "Settlement", "Freight", "Service Fee", "Shipping Cost",
])
def test_amount_aliases_are_reviewed_even_when_unparseable(label):
    assert risk_reason({label: "６３，０００.００元"}, 50_000)
    assert risk_reason({label: "待核对"}, 50_000)
    assert risk_reason({label: "456.70"}, 50_000) is None
    assert risk_reason({label: " "}, 50_000) is None


def test_payment_metadata_and_counts_are_not_charges():
    assert risk_reason({
        "付款日期": "2027-01-06", "付款方式": "转账", "结算单号": "700000", "收款方": "崇川制造",
        "支付渠道": "银行", "运费编号": "600000", "应付日期": "2027-02-01", "合计数量": 60000,
        "Payment Method": "wire", "Settlement_ID": "850000", "Payment Date": "20270101",
        "Total Qty": 70000, "Freight Code": "70001", "Shipping Address": "Boston",
        "是否付款": True, "是否结算": False, "付款人": "余静", "应付方": "远航商贸",
        "付款（日期）": "2027-01-06", "结算（单号）": "700000",
    }, 50_000) is None


@pytest.mark.parametrize("params", [
    {"1行单价": 15000, "1行数量": 2, "1行金额": 30000, "1行小计": 30000, "合计": 30000},
    {"1行服务单价": 15000, "1行数量": 2, "1行服务金额": 30000, "1行运费": 5000, "1行小计": 35000},
    {"row 1 unit_price": 12000, "row 1 qty": 3, "row 1 amount": 36000, "total": 36000},
    {"1行服务金额": 15000, "1行运输金额": 20000, "费用合计": 35000},
    {"1行单价": 20000, "1行数量": 1, "1行单价#2": 5000, "1行数量#2": 4},
    {"1行服务单价": 17000, "1行服务数量": 2, "1行服务小计": 34000, "1行运输小计": 12000},
    {"1行服务金额": 15000, "2行服务金额": 17000, "服务小计": 32000},
])
def test_unit_extensions_and_summaries_do_not_duplicate_costs(params):
    assert risk_reason(params, 50_000) is None
    assert risk_reason(params, 30_000)


def test_ordinal_and_named_quantities_match_the_corresponding_unit_price():
    assert risk_reason({"单价": 15000, "数量": 3, "单价#2": 5000, "数量#2": 1}, 50_000)
    assert risk_reason({"1行服务单价": 15000, "1行服务数量": 3, "1行运输单价": 5000, "1行运输数量": 1}, 50_000)


def test_invalid_threshold_or_money_still_requires_review():
    for threshold in (0, -1, float("inf"), float("nan")):
        assert risk_reason({"金额": 5}, threshold)
    for value in ("NaN", "1e199", "12,34"):
        assert risk_reason({"结算款": value}, 50_000)
    assert risk_reason({"1行单价": 18000, "1行数量": "3件"}, 50_000)


def test_frequency_limit_remains_separate_from_money():
    assert risk_reason({"sample_rate": -10_000_000}, 50_000)
    assert risk_reason({"采样频率": 9_999_999}, 50_000) is None
