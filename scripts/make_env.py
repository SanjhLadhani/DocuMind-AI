"""Creates .env from .env.example with freshly generated random secrets.

    python scripts/make_env.py                 # interactive: asks for the LLM API keys (Enter to skip)
    python scripts/make_env.py --force         # overwrite an existing .env
    python scripts/make_env.py --gemini-key KEY --groq-key KEY

Never commit the resulting .env (it is git-ignored).
"""
from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RANDOM = {"POSTGRES_PASSWORD": 24, "MINIO_ACCESS_KEY": 10, "MINIO_SECRET_KEY": 24, "API_SECRET_KEY": 32}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--gemini-key")
    ap.add_argument("--groq-key")
    args = ap.parse_args()

    target, example = ROOT / ".env", ROOT / ".env.example"
    if target.exists() and not args.force:
        print(".env already exists; use --force to overwrite it.")
        return 1
    gem, groq = args.gemini_key, args.groq_key
    if gem is None and sys.stdin.isatty():
        gem = input("Gemini API key (https://aistudio.google.com/apikey), Enter to skip: ").strip()
    if groq is None and sys.stdin.isatty():
        groq = input("Groq API key (optional fallback LLM), Enter to skip: ").strip()

    out = []
    for line in example.read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0].strip()
        if key in RANDOM:
            line = f"{key}={secrets.token_urlsafe(RANDOM[key])[:RANDOM[key]]}"
        elif key == "GEMINI_API_KEY" and gem:
            line = f"{key}={gem}"
        elif key == "GROQ_API_KEY" and groq:
            line = f"{key}={groq}"
        out.append(line)
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"Wrote {target}. Secrets were generated randomly; keep this file private.")
    if not gem:
        print("Note: GEMINI_API_KEY is empty - add it to .env before asking questions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
