"""Claim verification: source resolution, exact numeric matching, deterministic computation, LLM entailment."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from app.core.errors import PermanentError, TransientError
from app.intelligence import calculator
from app.prompts import qa_prompts
from app.providers.gemini import get_gateway
from app.transformation.numbers import number_tokens

_YEAR = re.compile(r"^(19|20)\d{2}$")


@dataclass
class Claim:
    text: str
    sources: list[str]
    computation: dict | None = None
    rendered: str = ""
    formula: str | None = None
    computed: str | None = None
    status: str = "pending"
    reason: str = ""
    cited: list[str] = field(default_factory=list)


def _norm(d: Decimal) -> Decimal:
    return abs(d).normalize()


def _evidence_numbers(aliases: list[str], amap: dict[str, dict]) -> set[Decimal]:
    nums: set[Decimal] = set()
    for a in aliases:
        e = amap[a]
        if e["type"] == "cell":
            blob = " ".join(str(x) for x in (e["raw"], e["row_label"], e["col_header"], e.get("unit_hint") or "", e.get("title") or ""))
            if e["numeric"] is not None:
                nums.add(_norm(Decimal(str(e["numeric"]))))
        else:
            blob = e["text"] + " " + e["doc_name"]
        for n in number_tokens(blob):
            nums.add(_norm(n))
    return nums


def parse_claims(raw: list) -> list[Claim]:
    out = []
    for c in raw or []:
        if not isinstance(c, dict) or not str(c.get("text", "")).strip():
            continue
        srcs = [str(s).strip() for s in (c.get("sources") or []) if str(s).strip()]
        comp = c.get("computation") if isinstance(c.get("computation"), dict) else None
        out.append(Claim(text=str(c["text"]).strip(), sources=srcs, computation=comp))
    return out


# Document/section identifiers are labels, not quoted figures: "Form 10-K", "Item 7A", "Note 5", "page 32", "Q3".
_IDENTIFIERS = re.compile(
    r"\b(?:Form\s+)?(?:10-?K|10-?Q|8-?K|20-?F|S-?1)\b|\b(?:Item|Note|Notes|Section|Table|Figure|Exhibit|Page|Pages|p\.|pp\.)\s*\d+[A-Za-z]?\b|\bQ[1-4]\b",
    re.I,
)


def _expand_table_labels(c: Claim, amap: dict[str, dict]) -> None:
    """The model sometimes cites a table label ([T1]) instead of a cell id. Resolve it to the cells of that table whose
    value the claim actually quotes; if none match, the label stays unknown and the claim is rejected."""
    if not any(re.fullmatch(r"T\d+", s) and s not in amap for s in c.sources):
        return
    claim_digits = {re.sub(r"[^0-9.]", "", m) for m in re.findall(r"\d[\d,]*(?:\.\d+)?", c.text)}
    claim_digits.discard("")
    out: list[str] = []
    for s in c.sources:
        if re.fullmatch(r"T\d+", s) and s not in amap:
            hits = [a for a, e in amap.items() if e.get("tlabel") == s and re.sub(r"[^0-9.]", "", str(e.get("raw") or "")) in claim_digits
                    and re.sub(r"[^0-9.]", "", str(e.get("raw") or ""))]
            out.extend(h for h in hits if h not in out)
            if not hits:
                out.append(s)
        elif s not in out:
            out.append(s)
    c.sources = out


def deterministic_check(c: Claim, amap: dict[str, dict], question: str) -> bool:
    _expand_table_labels(c, amap)
    for s in c.sources:
        if s not in amap:
            c.status, c.reason = "rejected", f"unknown source id '{s}'"
            return False
    text = c.text
    if c.computation:
        try:
            res = calculator.compute(c.computation, amap)
        except calculator.CalcError as e:
            c.status, c.reason = "rejected", f"computation invalid: {e}"
            return False
        for a in c.computation.get("operands", {}).values():
            if a not in c.sources:
                c.sources.append(a)
        if "{result}" in text:
            text = text.replace("{result}", res["text"])
        else:
            c.status, c.reason = "rejected", "computation given but claim text has no {result} placeholder"
            return False
        c.formula, c.computed = res["formula"], res["text"]
    elif "{result}" in text:
        c.status, c.reason = "rejected", "{result} placeholder without a computation"
        return False
    if not c.sources:
        c.status, c.reason = "rejected", "claim cites no evidence"
        return False
    c.rendered = text

    evidence = _evidence_numbers(c.sources, amap)
    allowed = {_norm(n) for n in number_tokens(question)}
    for n in number_tokens(_IDENTIFIERS.sub(" ", text.replace(c.computed or "\u0000", " "))):
        key = _norm(n)
        if key in evidence or key in allowed:
            continue
        if _YEAR.match(str(int(n))) and n == n.to_integral_value():
            continue
        c.status, c.reason = "rejected", f"number {n:f} does not appear in the cited evidence (quote figures exactly as written)"
        return False
    return True


def _evidence_line(a: str, e: dict) -> str:
    if e["type"] == "cell":
        return (f"[{a}] {e['doc_name']} p.{e['page_no']}, table \"{e.get('title') or 'untitled'}\" (units: {e.get('unit_hint') or 'not stated'}), "
                f"row \"{e['row_label']}\", column \"{e['col_header']}\": {e['raw']}" + (" [OCR scan: table structure may be unreliable]" if e.get("ocr") else ""))
    return f"[{a}] {e['doc_name']} p.{e['page_no']}: {e['text'][:900]}"


def entailment(claims: list[Claim], amap: dict[str, dict]) -> None:
    """Batched LLM judgement. Raises on provider failure so callers can fail closed instead of guessing."""
    todo = [c for c in claims if c.status == "pending"]
    if not todo:
        return
    blocks = []
    for i, c in enumerate(todo, 1):
        ev = "\n".join(f" - {_evidence_line(s, amap[s])}" for s in c.sources)
        comp = f"\nCOMPUTATION: {c.formula} = {c.computed}" if c.formula else ""
        blocks.append(f"CLAIM {i}: {c.rendered}\nEVIDENCE:\n{ev}{comp}")
    res = get_gateway().generate_json(qa_prompts.VERIFY_SYSTEM, qa_prompts.verify_prompt("\n\n".join(blocks)), "verify", max_tokens=2000, list_key="verdicts")
    verdicts = {}
    for v in (res.get("verdicts") or []):
        try:
            verdicts[int(v["id"])] = v
        except (KeyError, ValueError, TypeError):
            continue
    for i, c in enumerate(todo, 1):
        v = verdicts.get(i)
        if v and str(v.get("verdict", "")).lower() == "supported":
            c.status, c.reason = "verified", str(v.get("reason", ""))[:300]
        else:
            c.status = "rejected"
            c.reason = str((v or {}).get("reason") or "verifier did not confirm the claim")[:300]
