"""Deterministic arithmetic. The LLM only proposes an expression over cell IDs; the numbers are computed here."""
from __future__ import annotations

import ast
from decimal import ROUND_HALF_UP, Decimal, DivisionByZero, InvalidOperation, getcontext

getcontext().prec = 40
_BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b}


class CalcError(ValueError):
    pass


def safe_eval(expr: str, env: dict[str, Decimal]) -> Decimal:
    if not expr or len(expr) > 200:
        raise CalcError("empty or overly long expression")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise CalcError(f"bad expression: {e.msg}")

    def ev(n) -> Decimal:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            try:
                return _BIN[type(n.op)](ev(n.left), ev(n.right))
            except (DivisionByZero, InvalidOperation):
                raise CalcError("division by zero")
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return Decimal(str(n.value))
        if isinstance(n, ast.Name):
            if n.id not in env:
                raise CalcError(f"unknown operand '{n.id}'")
            return env[n.id]
        raise CalcError("only + - * / and parentheses are allowed")

    return ev(tree)


def compute(comp: dict, cells: dict[str, dict]) -> dict:
    """comp: {expression, operands:{var: alias}, unit?, decimals?}; cells: alias -> cell evidence dict.
    Operands from tables with different scales (thousands vs millions) are normalised to the largest scale."""
    operands: dict[str, str] = comp.get("operands") or {}
    if not operands:
        raise CalcError("computation has no operands")
    resolved = {}
    for var, alias in operands.items():
        c = cells.get(alias)
        if not c or c.get("type") != "cell":
            raise CalcError(f"operand '{var}' -> '{alias}' is not a table cell")
        if c["numeric"] is None:
            raise CalcError(f"operand '{var}' ({c['raw']!r}) is not numeric")
        resolved[var] = c
    ccy = {c["currency"] for c in resolved.values() if c.get("currency")}
    if len(ccy) > 1:
        raise CalcError(f"operands use different currencies: {sorted(ccy)}")
    is_pct = [c.get("unit") == "%" for c in resolved.values()]
    if any(is_pct) and not all(is_pct):
        raise CalcError("operands mix percentages and amounts")
    mults = {v: int(c.get("scale_mult") or 1) for v, c in resolved.items()}
    top = max(mults.values())
    env = {v: Decimal(str(c["numeric"])) * Decimal(mults[v]) / Decimal(top) for v, c in resolved.items()}
    value = safe_eval(comp["expression"], env)
    decimals = int(comp.get("decimals", 1) if comp.get("decimals") is not None else 1)
    decimals = max(0, min(4, decimals))
    if comp.get("unit") == "%":
        decimals = max(decimals, 2)  # percentages are reported to two decimals so a rounded '16%' can never replace 15.67%
    q = Decimal(1).scaleb(-decimals)
    rounded = value.quantize(q, rounding=ROUND_HALF_UP)
    unit = comp.get("unit") or ""
    text = f"{rounded:,.{decimals}f}"
    if unit == "%":
        text += "%"
    formula = comp["expression"]
    for v, c in resolved.items():
        formula = formula.replace(v, f"{Decimal(str(c['numeric'])):f}")
    return {"value": rounded, "text": text, "formula": f"{comp['expression']}  [{formula}]", "scale_note": None if len(set(mults.values())) == 1 else "operands normalised to a common scale"}
