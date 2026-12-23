"""Automated evaluation of the DocuMind AI question-answering API.

Runs every case in cases.json (plus questions from datasets/ground_truth/*.json for scanned documents) against a
running API and scores:
  * answer correctness (numeric match with tolerance / required text / correct refusal)
  * citation validity (every claim cited, expected document+page cited, bbox well-formed)
  * region accuracy (the cited bbox, cut out of the real PDF, actually contains the evidence number)
  * refusal behaviour on unanswerable / out-of-scope / false-premise questions
Cases whose documents are not ingested are reported as SKIPPED (never silently dropped).

    python evaluation/run_eval.py                      # everything that can run
    python evaluation/run_eval.py --category lookup    # one category
    python evaluation/run_eval.py --ids q01 c01 t01    # specific cases
Reports: evaluation/reports/eval_<timestamp>.json and .md
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERE = Path(__file__).resolve().parent
SAMPLES = ROOT / "datasets" / "samples"
API = os.environ.get("API_URL", "http://localhost:8000").rstrip("/")
API_KEY = os.environ.get("API_KEY", "")


def http(path: str, payload: dict | None = None, timeout: int = 300):
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["X-API-Key"] = API_KEY
    req = urllib.request.Request(API + path, data=json.dumps(payload).encode() if payload is not None else None, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout)


PROVIDER_ERR = re.compile(r"provider|rate limit|quota|unavailable|RESOURCE_EXHAUSTED|503|429|Request too large|timed out", re.I)


def ask(question: str, doc_ids: list[str]) -> dict:
    """Consumes the SSE stream and returns {claims, refused, refusal, errors, done, latency_s}."""
    t0 = time.time()
    out = {"claims": [], "refused": False, "refusal": None, "errors": [], "done": {}, "notices": []}
    with http("/api/v1/chat/stream", {"question": question, "document_ids": doc_ids}) as r:
        event, data = None, []
        for raw in r:
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif line == "" and event:
                try:
                    payload = json.loads("\n".join(data)) if data else {}
                except ValueError:
                    payload = {}
                if event == "claim":
                    out["claims"].append(payload)
                elif event == "refusal":
                    out["refused"], out["refusal"] = True, payload
                elif event == "error":
                    out["errors"].append(payload)
                elif event == "notice":
                    out["notices"].append(payload)
                elif event == "done":
                    out["done"] = payload
                event, data = None, []
    out["latency_s"] = round(time.time() - t0, 1)
    return out


# ---------------------------------------------------------------- scoring helpers
NUM = re.compile(r"(?<![\w.])\$?\(?(-?\d[\d,]*(?:\.\d+)?)\)?\s*(trillion|billion|million|thousand|%|percent|percentage points?)?", re.I)


def numbers_in(text: str) -> list[float]:
    """Every number in the text, plus unit-scaled variants (billion -> millions) so '$391.0 billion' matches 391035 +- tol."""
    vals: list[float] = []
    for m in NUM.finditer(text or ""):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        unit = (m.group(2) or "").lower()
        vals.append(v)
        if unit == "billion":
            vals.append(v * 1_000)
        elif unit == "trillion":
            vals.append(v * 1_000_000)
        elif unit == "thousand":
            vals.append(v / 1_000)
    return vals


def numeric_ok(claims: list[dict], exp: dict) -> tuple[bool, str]:
    want, tol, mode = float(exp["value"]), float(exp["tolerance"]), exp.get("tolerance_mode", "rel")
    pool: list[float] = []
    for c in claims:
        pool += numbers_in(c.get("text", ""))
        if c.get("computed") not in (None, ""):
            try:
                pool.append(float(str(c["computed"]).replace(",", "")))
            except ValueError:
                pass
    wants = [want] + [float(x) for x in exp.get("accept_also", [])]  # e.g. a rounded figure the filing itself states
    for v in pool:
        for w in wants:
            ok = abs(v - w) <= tol if mode == "abs" else abs(v - w) <= abs(w) * tol
            if ok:
                return True, f"found {v:g}"
    return False, f"expected {want:g} (+-{tol}{'' if mode == 'abs' else ' rel'}), saw {sorted(set(round(x, 3) for x in pool))[:8]}"


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


STOP = {"a", "an", "the", "of", "to", "in", "on", "and", "or", "as", "is", "was", "were", "for", "by", "at", "it", "its"}


def text_ok(claims: list[dict], exp: dict) -> tuple[bool, str]:
    blob = " ".join(c.get("text", "") for c in claims).lower()
    norm = lambda s: re.sub(r"[\s,]+", " ", s.lower()).strip()
    for a in exp["any_of"]:
        if norm(a) in norm(blob):
            return True, f"contains {a!r}"
    if exp.get("match") != "anls":
        return False, f"none of {exp['any_of']} in answer"
    # DocVQA-style scoring for scanned pages: punctuation-insensitive, edit similarity on the best-matching span of the
    # answer (OCR-level slips like 'A. G. Monk' for 'A. C. Monk' pass, '2' for '3' never does), and for long free-text
    # golds, the gold's content words appearing in the answer.
    toks = lambda s: re.sub(r"[^a-z0-9 ]+", " ", s.lower().replace("'s", "")).split()
    bt = toks(blob)
    for a in exp["any_of"]:
        at = toks(a)
        if not at:
            continue
        gold = " ".join(at)
        if f" {gold} " in f" {' '.join(bt)} ":
            return True, f"contains {a!r} (punctuation-insensitive)"
        best = 0.0
        for n in {max(1, len(at) - 1), len(at), len(at) + 1}:
            for i in range(0, max(1, len(bt) - n + 1)):
                span = " ".join(bt[i:i + n])
                if span:
                    best = max(best, 1 - _lev(gold, span) / max(len(gold), len(span)))
        if best >= 0.8 and not gold.isdigit():
            return True, f"near match for {a!r} (similarity {best:.2f})"
        content = [t.rstrip("s") for t in at if t not in STOP]
        if len(content) >= 3:
            have = {t.rstrip("s") for t in bt}
            rec = sum(t in have for t in content) / len(content)
            if rec >= 0.75:
                return True, f"paraphrase of {a!r} (content-word recall {rec:.2f})"
    return False, f"none of {exp['any_of']} in answer"


def pdf_region_text(filename: str, page_no: int, bbox: list[float]) -> str:
    import pymupdf

    path = SAMPLES / filename
    if not path.exists():
        return ""
    with pymupdf.open(path) as d:
        page = d[page_no - 1]
        r = pymupdf.Rect(bbox) + (-2, -2, 2, 2)  # tiny tolerance for glyph edges
        if page.rotation:
            r = r * page.derotation_matrix
            r.normalize()
        return page.get_text("text", clip=r)


def citation_checks(claims: list[dict], case: dict, doc_names: dict[str, str]) -> dict:
    """doc_names maps document_id -> original filename."""
    uncited = [i for i, c in enumerate(claims) if not c.get("citations")]
    bad_box, region_total, region_hit = 0, 0, 0
    expected_pages = {k: set(v) for k, v in (case.get("pages") or {}).items()}
    page_hit = {k: False for k in expected_pages}
    needles = [n.replace(",", "") for n in case.get("evidence_numbers", [])]
    covered: set[str] = set()
    claims_supported = 0
    for c in claims:
        claim_nums = {f"{v:g}" if v != int(v) else str(int(v)) for v in numbers_in(c.get("text", "")) if not (1900 <= v <= 2100 and v == int(v))}
        claim_nums |= {m.replace(",", "") for m in re.findall(r"\d[\d,]*(?:\.\d+)?", c.get("text", ""))}
        supported = False
        for ct in c.get("citations", []):
            bb = ct.get("bbox")
            if not (isinstance(bb, list) and len(bb) == 4 and all(isinstance(v, (int, float)) for v in bb) and bb[0] < bb[2] and bb[1] < bb[3]):
                bad_box += 1
            fname = doc_names.get(ct.get("document_id", ""), ct.get("document_name", ""))
            key = next((k for k in expected_pages if fname.startswith(k)), None)
            if key and ct.get("page_no") in expected_pages[key]:
                page_hit[key] = True
            if needles and isinstance(bb, list) and len(bb) == 4:
                region_total += 1
                txt = pdf_region_text(fname, ct["page_no"], bb).replace(",", "")
                hits = [n for n in needles if n in txt]
                if hits:
                    region_hit += 1
                    covered.update(hits)
                if any(n in txt for n in claim_nums if n):  # the box holds a number the claim states (e.g. "$648.1 billion", "16%")
                    supported = True
        claims_supported += supported
    return {
        "all_claims_cited": not uncited and bool(claims),
        "bbox_wellformed": bad_box == 0,
        "expected_pages_cited": all(page_hit.values()) if page_hit else None,
        # right region = every needed table value is inside some cited box, OR every claim's own figure is inside its cited box
        "region_contains_evidence": ((set(needles) <= covered) or (bool(claims) and claims_supported == len(claims))) if needles else None,
        "region_checked": region_total,
    }


def score(case: dict, res: dict, doc_names: dict[str, str]) -> dict:
    exp = case["expect"]
    claims = res["claims"]
    r = {"id": case["id"], "category": case["category"], "question": case["question"], "latency_s": res["latency_s"],
         "refused": res["refused"], "n_claims": len(claims), "errors": res["errors"]}
    if res["errors"] and not claims and not res["refused"]:
        r.update(outcome="error", passed=False, detail=f"API error: {res['errors'][0].get('message')}")
        return r
    kind = exp["kind"]
    cit = citation_checks(claims, case, doc_names) if claims else {}
    r["citations"] = cit
    if kind == "refusal":
        forbid = [f.lower() for f in exp.get("forbidden_text", [])]
        said = " ".join(c.get("text", "") for c in claims).lower()
        if res["refused"] and not claims:
            r.update(outcome="correct_refusal", passed=True, detail="refused as expected")
        elif claims and any(f in said for f in forbid):
            r.update(outcome="accepted_false_premise", passed=False, detail="answer repeats the false premise")
        elif claims:
            r.update(outcome="hallucinated_answer", passed=False, detail="answered an unanswerable question")
        else:
            r.update(outcome="no_output", passed=False, detail="no claims and no refusal")
        return r
    if kind == "refusal_or_cited":
        ok = (res["refused"] and not claims) or (claims and cit.get("all_claims_cited"))
        r.update(outcome="ok" if ok else "uncited_answer", passed=bool(ok), detail="refused or fully cited" if ok else "answered without citations")
        return r
    if res["refused"] and not claims:
        r.update(outcome="wrong_refusal", passed=False, detail=(res["refusal"] or {}).get("message", "refused"))
        return r
    ok, why = numeric_ok(claims, exp) if kind == "numeric" else text_ok(claims, exp)
    # Region accuracy is the real test of a citation (the box cut from the PDF holds the evidence); a fixed page list would
    # wrongly fail a correct citation of a number that the filing repeats on several pages.
    cite_ok = bool(cit.get("all_claims_cited")) and bool(cit.get("bbox_wellformed")) and cit.get("region_contains_evidence") is not False
    r["answer_correct"], r["citation_valid"] = ok, cite_ok
    r["region_ok"] = cit.get("region_contains_evidence")
    r["passed"] = ok and cite_ok
    r["outcome"] = "pass" if r["passed"] else ("wrong_answer" if not ok else "bad_citation")
    r["detail"] = why
    return r


def scanned_cases(docs: list[dict]) -> list[dict]:
    """Questions from the DocVQA ground truth. A refusal on an unreadable page is reported separately from a wrong answer."""
    gt_file = ROOT / "datasets" / "ground_truth" / "SCANNED_DOCVQA_sample.ground_truth.json"
    if not gt_file.exists() or not any(d["filename"].startswith("SCANNED") for d in docs):
        return []
    cases = []
    for page in json.loads(gt_file.read_text(encoding="utf-8")):
        for q in page["questions"]:
            ans = [a for a in q["answers"]]
            question = q["question"].replace("\ufffd", '"')  # the dataset's curly quotes arrive as U+FFFD
            cases.append({"id": f"s_{q['source_id']}", "category": "scanned", "question": question, "docs": ["SCANNED"],
                          "expect": {"kind": "text", "any_of": ans, "match": "anls"}, "pages": {"SCANNED": [page["page"]]}, "evidence_numbers": []})
    return cases


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="*")
    ap.add_argument("--category", nargs="*")
    ap.add_argument("--min-pass-rate", type=float, default=0.0, help="exit 1 if the pass rate of executed cases is below this")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds between questions (rate limits)")
    ap.add_argument("--provider-retries", type=int, default=3, help="re-ask a case this many times when the AI providers are unavailable")
    ap.add_argument("--provider-wait", type=float, default=45.0, help="base seconds to wait before such a retry (grows linearly)")
    args = ap.parse_args()

    try:
        with http("/api/v1/documents?limit=500", timeout=30) as r:
            docs = json.load(r)["items"]
    except Exception as e:
        print(f"Cannot reach the API at {API}: {e}")
        return 2
    by_key: dict[str, dict] = {}
    for d in docs:
        if d.get("queryable"):
            by_key.setdefault(d["filename"].split("_")[0].split(".")[0].upper(), d)
    doc_names = {d["id"]: d["filename"] for d in docs}

    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))["cases"] + scanned_cases(docs)
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
    if args.category:
        cases = [c for c in cases if c["category"] in args.category]

    results, skipped = [], []
    for c in cases:
        missing = [k for k in c["docs"] if k not in by_key]
        if missing:
            skipped.append({"id": c["id"], "category": c["category"], "reason": f"document(s) not ingested/queryable: {', '.join(missing)}"})
            continue
        ids = [by_key[k]["id"] for k in c["docs"]]
        for attempt in range(args.provider_retries + 1):
            try:
                res = ask(c["question"], ids)
            except Exception as e:
                res = {"claims": [], "refused": False, "refusal": None, "errors": [{"message": str(e)}], "done": {}, "latency_s": 0}
            sc = score(c, res, doc_names)
            # an outage of the AI providers says nothing about answer quality: wait for capacity and ask again, and
            # report what is still left over as provider_errors, never as a wrong answer
            if sc["outcome"] != "error" or not PROVIDER_ERR.search(sc.get("detail", "")) or attempt == args.provider_retries:
                break
            wait = args.provider_wait * (attempt + 1)
            print(f"       {c['id']:<8} provider unavailable; retrying in {wait:.0f}s ({attempt + 1}/{args.provider_retries})", flush=True)
            time.sleep(wait)
        if sc["outcome"] == "error" and PROVIDER_ERR.search(sc.get("detail", "")):
            sc["outcome"] = "provider_error"
        sc["attempts"] = attempt + 1
        sc["answer"] = " ".join(x.get("text", "") for x in res["claims"])[:600]
        results.append(sc)
        mark = "PASS" if sc["passed"] else "FAIL"
        print(f"[{mark}] {sc['id']:<8} {sc['category']:<18} {sc['outcome']:<22} {sc['latency_s']:>5}s  {sc.get('detail', '')[:90]}", flush=True)
        if args.pause:
            time.sleep(args.pause)

    summarize(results, skipped)
    n = len(results)
    rate = (sum(r["passed"] for r in results) / n) if n else 0.0
    return 1 if (n and rate < args.min_pass_rate) else 0


def summarize(results: list[dict], skipped: list[dict]) -> None:
    n = len(results)
    cats: dict[str, list[dict]] = {}
    for r in results:
        cats.setdefault(r["category"], []).append(r)
    scored = [r for r in results if "answer_correct" in r]
    traps = [r for r in results if r["category"] in ("unanswerable", "unanswerable_scope", "adversarial")]
    scanned = cats.get("scanned", [])
    metrics = {
        "executed": n, "skipped": len(skipped),
        "pass_rate": round(sum(r["passed"] for r in results) / n, 3) if n else None,
        "answer_accuracy_on_answerable": round(sum(r["answer_correct"] for r in scored) / len(scored), 3) if scored else None,
        "citation_validity": round(sum(r["citation_valid"] for r in scored) / len(scored), 3) if scored else None,
        "region_accuracy": (lambda xs: round(sum(xs) / len(xs), 3) if xs else None)([r["region_ok"] for r in scored if r.get("region_ok") is not None]),
        "trap_handling": round(sum(r["passed"] for r in traps) / len(traps), 3) if traps else None,
        "hallucinated_answers_on_traps": sum(r["outcome"] in ("hallucinated_answer", "accepted_false_premise") for r in traps),
        "wrong_refusals": sum(r["outcome"] == "wrong_refusal" for r in results),
        "provider_errors": sum(r["outcome"] == "provider_error" for r in results),
        "pass_rate_excluding_provider_errors": (lambda xs: round(sum(r["passed"] for r in xs) / len(xs), 3) if xs else None)(
            [r for r in results if r["outcome"] != "provider_error"]),
        "scanned_wrong_answers": sum(r["outcome"] == "wrong_answer" for r in scanned),
        "scanned_abstained": sum(r["outcome"] == "wrong_refusal" for r in scanned),
        "avg_latency_s": round(sum(r["latency_s"] for r in results) / n, 1) if n else None,
    }
    per_cat = {k: {"passed": sum(r["passed"] for r in v), "total": len(v)} for k, v in cats.items()}
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rep = HERE / "reports"
    rep.mkdir(exist_ok=True)
    (rep / f"eval_{stamp}.json").write_text(json.dumps({"metrics": metrics, "by_category": per_cat, "results": results, "skipped": skipped}, indent=1), encoding="utf-8")
    lines = [f"# DocuMind AI evaluation - {stamp}", "", "| Metric | Value |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in metrics.items()]
    lines += ["", "| Category | Passed | Total |", "|---|---|---|"] + [f"| {k} | {v['passed']} | {v['total']} |" for k, v in per_cat.items()]
    lines += ["", "## Failures", ""]
    fails = [r for r in results if not r["passed"]]
    lines += [f"- **{r['id']}** ({r['outcome']}): {r['question']} -> {r.get('detail', '')}" for r in fails] or ["None."]
    if skipped:
        lines += ["", "## Skipped (documents not ingested)", ""] + [f"- {s['id']}: {s['reason']}" for s in skipped]
    (rep / f"eval_{stamp}.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n" + "\n".join(lines[:4 + len(metrics)]))
    print(f"\nReport: evaluation/reports/eval_{stamp}.md")


if __name__ == "__main__":
    sys.exit(main())
