from decimal import Decimal

import pytest

from app.intelligence import calculator
from app.transformation.numbers import number_tokens, parse_cell, scale_from_text


@pytest.mark.parametrize(
    "raw,num,ccy,unit",
    [
        ("$ 391,035", Decimal("391035"), "USD", None),
        ("(1,234)", Decimal("-1234"), None, None),
        ("(565", Decimal("-565"), None, None),
        ("12.5%", Decimal("12.5"), None, "%"),
        ("96,169", Decimal("96169"), None, None),
        ("-7", Decimal("-7"), None, None),
        ("abc", None, None, None),
        ("", None, None, None),
    ],
)
def test_parse_cell(raw, num, ccy, unit):
    p = parse_cell(raw)
    assert p.numeric == num
    assert p.currency == ccy
    assert p.unit == unit


def test_dash_is_nil_not_zero():
    p = parse_cell("—")
    assert p.numeric is None and p.is_nil


def test_scale_hint():
    assert scale_from_text("(In millions, except per share amounts)") == ("millions", 10**6)
    assert scale_from_text("Amounts in thousands") == ("thousands", 10**3)
    assert scale_from_text("no unit here") == (None, 1)


def test_number_tokens_strips_separators():
    assert Decimal("391035") in number_tokens("Net sales were $391,035 million")


def test_safe_eval_basic_and_rejections():
    assert calculator.safe_eval("(a-b)/b*100", {"a": Decimal(110), "b": Decimal(100)}) == Decimal(10)
    for bad in ["__import__('os')", "a**2", "a.real", "open('x')", "lambda: 1", "[1,2]"]:
        with pytest.raises(calculator.CalcError):
            calculator.safe_eval(bad, {"a": Decimal(1)})
    with pytest.raises(calculator.CalcError):
        calculator.safe_eval("a/0", {"a": Decimal(1)})
    with pytest.raises(calculator.CalcError):
        calculator.safe_eval("zzz+1", {"a": Decimal(1)})


def _cell(v, mult=1, ccy=None, unit=None):
    return {"type": "cell", "numeric": Decimal(v), "raw": str(v), "scale_mult": mult, "currency": ccy, "unit": unit}


def test_percent_change_exact():
    cells = {"x1": _cell(31370), "x2": _cell(29915)}
    r = calculator.compute({"expression": "(a-b)/b*100", "operands": {"a": "x1", "b": "x2"}, "unit": "%", "decimals": 1}, cells)
    assert r["text"] == "4.86%"  # percentages are always reported to at least two decimals


def test_mixed_scales_are_normalised():
    # 5,000 thousand vs 4 million -> difference must be 1 million, not 4,996
    cells = {"x1": _cell(5000, 10**3), "x2": _cell(4, 10**6)}
    r = calculator.compute({"expression": "a-b", "operands": {"a": "x1", "b": "x2"}, "decimals": 0}, cells)
    assert r["value"] == Decimal(1)


def test_currency_and_percent_mixing_rejected():
    with pytest.raises(calculator.CalcError):
        calculator.compute({"expression": "a-b", "operands": {"a": "x1", "b": "x2"}}, {"x1": _cell(1, ccy="USD"), "x2": _cell(1, ccy="EUR")})
    with pytest.raises(calculator.CalcError):
        calculator.compute({"expression": "a-b", "operands": {"a": "x1", "b": "x2"}}, {"x1": _cell(1, unit="%"), "x2": _cell(1)})


def test_non_numeric_operand_rejected():
    c = _cell(1)
    c["numeric"] = None
    with pytest.raises(calculator.CalcError):
        calculator.compute({"expression": "a", "operands": {"a": "x1"}}, {"x1": c})
