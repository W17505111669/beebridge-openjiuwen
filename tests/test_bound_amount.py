import pytest
from packages.openjiuwen_legacy_mcp.amounts import resolve_amount

def test_amount_binding():
    assert resolve_amount("total_cost", {"total_cost":63000}, None) == 63000
    assert resolve_amount(None, {"amount":63000}, None) == 63000
    assert resolve_amount("", {"count":2}, None) is None
    assert resolve_amount("", {}, 999999) == 999999
    for key,data,top in [("total_cost",{},None),("total_cost",{"total_cost":63000},100),
                         (None,{"total_cost":63000},None),("amount",{"amount":"0.001"},None)]:
        with pytest.raises(ValueError):
            resolve_amount(key,data,top)
