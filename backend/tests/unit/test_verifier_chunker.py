from decimal import Decimal

from app.intelligence import verifier
from app.transformation import chunker

AMAP = {
    "x1": {"type": "cell", "numeric": Decimal("391035"), "raw": "391,035", "row_label": "Total net sales", "col_header": "Years ended September 28, 2024",
           "scale_mult": 10**6, "currency": None, "unit": None, "unit_hint": "In millions", "title": "STATEMENTS OF OPERATIONS", "doc_name": "AAPL", "page_no": 32},
    "x2": {"type": "cell", "numeric": Decimal("383285"), "raw": "383,285", "row_label": "Total net sales", "col_header": "Years ended September 30, 2023",
           "scale_mult": 10**6, "currency": None, "unit": None, "unit_hint": "In millions", "title": "STATEMENTS OF OPERATIONS", "doc_name": "AAPL", "page_no": 32},
    "b1": {"type": "chunk", "text": "Gross margin percentage was 46.2% in 2024.", "doc_name": "AAPL", "page_no": 33, "kind": "text"},
}


def _with_labels():
    m = {k: dict(v) for k, v in AMAP.items()}
    m["x1"]["tlabel"] = "T1"
    m["x2"]["tlabel"] = "T1"
    return m


def claim(text, sources, comp=None):
    return verifier.Claim(text=text, sources=sources, computation=comp)


def test_exact_number_passes():
    c = claim("Apple's total net sales for fiscal 2024 were $391,035 million.", ["x1"])
    assert verifier.deterministic_check(c, AMAP, "What were total net sales?")


def test_rounded_or_fabricated_number_rejected():
    c = claim("Apple's total net sales were $391.0 billion.", ["x1"])
    assert not verifier.deterministic_check(c, AMAP, "q")
    assert "does not appear" in c.reason
    c2 = claim("Apple's total net sales were $400,000 million.", ["x1"])
    assert not verifier.deterministic_check(c2, AMAP, "q")


def test_unknown_or_missing_source_rejected():
    assert not verifier.deterministic_check(claim("Sales were $391,035 million.", ["x99"]), AMAP, "q")
    assert not verifier.deterministic_check(claim("Sales were $391,035 million.", []), AMAP, "q")


def test_text_source_numbers():
    assert verifier.deterministic_check(claim("The gross margin percentage was 46.2% in 2024.", ["b1"]), AMAP, "q")
    assert not verifier.deterministic_check(claim("The gross margin percentage was 47.2%.", ["b1"]), AMAP, "q")


def test_computation_is_done_by_the_system():
    comp = {"expression": "(a-b)/b*100", "operands": {"a": "x1", "b": "x2"}, "unit": "%", "decimals": 1}
    c = claim("Net sales grew {result} from fiscal 2023 to 2024.", ["x1"], comp)
    assert verifier.deterministic_check(c, AMAP, "q")
    assert c.computed == "2.02%"
    assert "x2" in c.sources  # operands are auto-cited
    assert "2.02%" in c.rendered


def test_computation_requires_placeholder_and_valid_operands():
    comp = {"expression": "a-b", "operands": {"a": "x1", "b": "b1"}}
    assert not verifier.deterministic_check(claim("Difference is {result}.", ["x1"], comp), AMAP, "q")
    comp2 = {"expression": "a-b", "operands": {"a": "x1", "b": "x2"}}
    assert not verifier.deterministic_check(claim("Difference is huge.", ["x1"], comp2), AMAP, "q")


def test_model_cannot_smuggle_a_wrong_result_in_text():
    comp = {"expression": "a-b", "operands": {"a": "x1", "b": "x2"}, "decimals": 0}
    c = claim("Net sales rose by 9,999 and by {result}.", ["x1", "x2"], comp)
    assert not verifier.deterministic_check(c, AMAP, "q")


def test_parse_claims_ignores_garbage():
    out = verifier.parse_claims([{"text": " ", "sources": ["x1"]}, "nope", {"text": "ok", "sources": ["x1"], "computation": "bad"}])
    assert len(out) == 1 and out[0].computation is None


def test_split_text_respects_limit_and_keeps_content():
    text = " ".join(f"Sentence number {i} talks about revenue." for i in range(120))
    parts = chunker.split_text(text, 300)
    assert all(len(p) <= 300 for p in parts)
    assert " ".join(parts).replace("  ", " ") == " ".join(text.split())


def test_table_chunks_repeat_header_and_title():
    grid = [["", "2024", "2023"]] + [[f"row{i}", str(i), str(i + 1)] for i in range(60)]
    parts = chunker.table_chunks(grid, 1, "INCOME", "In millions", "ctx")
    assert len(parts) == 3
    assert all("INCOME" in p and "units: In millions" in p and "| 2024 | 2023 |" in p for p in parts)


def test_table_label_citation_is_resolved_to_the_quoted_cell():
    amap = _with_labels()
    c = claim("Apple's total net sales for fiscal 2024 were $391,035 million.", ["T1"])
    assert verifier.deterministic_check(c, amap, "q")
    assert c.sources == ["x1"], "only the cell whose value the claim quotes is kept"


def test_table_label_with_unquoted_number_is_still_rejected():
    amap = _with_labels()
    c = claim("Apple's total net sales were $999,999 million.", ["T1"])
    assert not verifier.deterministic_check(c, amap, "q")
    assert "unknown source" in c.reason


def test_form_and_section_labels_are_not_treated_as_quoted_figures():
    c = claim("According to Apple's 2024 Form 10-K (Item 7, page 32), total net sales in fiscal 2024 were $391,035 million.", ["x1"])
    assert verifier.deterministic_check(c, AMAP, "q"), c.reason


def test_a_fabricated_figure_next_to_a_label_is_still_rejected():
    c = claim("According to the Form 10-K, total net sales were $400,000 million.", ["x1"])
    assert not verifier.deterministic_check(c, AMAP, "q")
