import pytest
from packages.openjiuwen_legacy_mcp.amounts import as_money

@pytest.mark.parametrize("x",[0,-1,"0.001","1.239","NaN","Infinity",1000000001,True])
def test_invalid(x):
    with pytest.raises(ValueError):
        as_money(x)

def test_boundaries():
    assert [as_money(v) for v in ["0.01","12.340",50000,1000000000]] == [0.01,12.34,50000,1000000000]
