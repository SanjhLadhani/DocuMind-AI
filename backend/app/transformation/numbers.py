import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY"}
SCALES = {"thousand": 10**3, "thousands": 10**3, "million": 10**6, "millions": 10**6, "billion": 10**9, "billions": 10**9}
DASHES = {"-", "–", "—", "−", "— ", "nm", "n/a", "na", "n.m."}

_NUM_RE = re.compile(r"^\(?-?\s*[\d]{1,3}(?:,\d{3})*(?:\.\d+)?\)?%?$|^\(?-?\s*\d+(?:\.\d+)?\)?%?$")
_SCALE_RE = re.compile(r"\bin\s+(thousands|millions|billions|thousand|million|billion)\b", re.I)
_CCY_RE = re.compile(r"(\$|€|£|¥)")


@dataclass
class ParsedCell:
    numeric: Decimal | None
    currency: str | None
    unit: str | None  # '%' when a percentage
    is_nil: bool = False


def is_year(s: str) -> bool:
    s = s.strip()
    return bool(re.fullmatch(r"(19|20)\d{2}", s))


def parse_cell(raw: str | None) -> ParsedCell:
    if raw is None:
        return ParsedCell(None, None, None)
    s = raw.replace("\u00a0", " ").replace("\n", " ").strip()
    if not s:
        return ParsedCell(None, None, None)
    if s.lower() in DASHES:
        return ParsedCell(None, None, None, is_nil=True)
    currency = None
    m = _CCY_RE.search(s)
    if m:
        currency = CURRENCY_SYMBOLS[m.group(1)]
    t = _CCY_RE.sub("", s).strip()
    t = t.replace(" ", "")
    # ")" missing/extra: "(1,234" or "1,234)"
    neg = t.startswith("(") or t.endswith(")") and t.count("(") + t.count(")") == 1 and t.startswith("-")
    if t.startswith("(") and not t.endswith(")"):
        t = t + ")"
    if not _NUM_RE.match(t):
        return ParsedCell(None, currency, None)
    unit = "%" if t.endswith("%") else None
    core = t.replace("%", "").replace(",", "").replace("(", "").replace(")", "")
    negative = t.startswith("(") or core.startswith("-")
    core = core.lstrip("-")
    try:
        val = Decimal(core)
    except InvalidOperation:
        return ParsedCell(None, currency, unit)
    if negative or neg:
        val = -val
    return ParsedCell(val, currency, unit)


def looks_numeric(raw: str | None) -> bool:
    return parse_cell(raw).numeric is not None


def scale_from_text(text: str | None) -> tuple[str | None, int]:
    if not text:
        return None, 1
    m = _SCALE_RE.search(text)
    if not m:
        return None, 1
    word = m.group(1).lower()
    return word if word.endswith("s") else word + "s", SCALES[word]


def number_tokens(text: str) -> list[Decimal]:
    """All numeric literals in a piece of prose, with thousands separators removed."""
    out: list[Decimal] = []
    for m in re.finditer(r"(?<![\w.])\(?\$?\s?-?\d[\d,]*(?:\.\d+)?\)?%?", text):
        tok = m.group(0)
        cleaned = re.sub(r"[^\d.\-]", "", tok)
        if cleaned in {"", "-", "."}:
            continue
        try:
            out.append(Decimal(cleaned))
        except InvalidOperation:
            continue
    return out
