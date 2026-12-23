"""Checks that every gold number in cases.json really appears on the expected page of the source PDF.

Run before trusting a score: a wrong gold value would blame the system for the dataset's mistake.
    python evaluation/validate_gold.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "datasets" / "samples"


def main() -> int:
    cases = json.loads((Path(__file__).parent / "cases.json").read_text(encoding="utf-8"))["cases"]
    cache: dict[str, list[str]] = {}
    bad = 0
    for c in cases:
        needles = c.get("evidence_numbers") or c["expect"].get("any_of") or []
        for n in needles:
            found = False
            for key, pages in (c.get("pages") or {}).items():
                pdf = SAMPLES / f"{key}_2024_10K.pdf"
                if not pdf.exists():
                    print(f"MISSING {pdf.name} for {c['id']}")
                    bad += 1
                    found = True
                    break
                if key not in cache:
                    with pymupdf.open(pdf) as d:
                        cache[key] = [p.get_text() for p in d]
                texts = cache[key]
                if any(p <= len(texts) and n in texts[p - 1] for p in pages):
                    found = True
                    break
            if not found:
                print(f"FAIL  {c['id']}: {n!r} is not on any listed page of {list((c.get('pages') or {}))}")
                bad += 1
    print(f"{len(cases)} cases checked, {bad} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
