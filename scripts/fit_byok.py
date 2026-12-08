#!/usr/bin/env python3
"""Recommended key path for the Sluice/Rakho fit prompt.

The key never goes to a Rakho server. docs/fit.html is the no-key detector
page (a static file). Paste a key in the browser only if you have read that
file; CORS often blocks it. Prefer this CLI.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROMPT = ROOT / "docs" / "fit-prompt.md"

PROVIDERS = {
    "openai": ("https://api.openai.com/v1/chat/completions", "gpt-4o-mini"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "openai/gpt-4o-mini"),
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "llama-3.3-70b-versatile"),
}


def system_prompt() -> str:
    text = PROMPT.read_text(encoding="utf-8")
    marker = "## System"
    if marker in text:
        return text.split(marker, 1)[1].strip()
    return text


def user_payload(url: str, idea: str, concerns: str, source: str) -> str:
    return (
        f"URL: {url or '(none)'}\n\n"
        f"IDEA:\n{idea or '(none)'}\n\n"
        f"CONCERNS:\n{concerns or '(none)'}\n\n"
        f"FETCHED SOURCE (README / paste):\n{source[:24000] or '(none)'}\n"
    )


def chat(base: str, model: str, key: str, system: str, user: str) -> str:
    body = json.dumps(
        {
            "model": model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
    ).encode()
    req = urllib.request.Request(
        base,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        err = exc.read().decode()[:800]
        raise SystemExit(f"provider HTTP {exc.code}: {err}") from exc
    return data["choices"][0]["message"]["content"]


def parse_json(raw: str) -> dict:
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        text = text.rsplit("```", 1)[0]
    return json.loads(text)


def main() -> int:
    p = argparse.ArgumentParser(description="BYOK fit report for Sluice and Rakho")
    p.add_argument("--url", default="")
    p.add_argument("--idea", default="")
    p.add_argument("--concerns", default="")
    p.add_argument("--source", default="", help="README or paste")
    p.add_argument("--source-file", type=Path)
    p.add_argument("--provider", choices=sorted(PROVIDERS), default="openai")
    p.add_argument("--base", default="", help="Override OpenAI-compatible chat completions URL")
    p.add_argument("--model", default="")
    p.add_argument("--key-env", default="", help="Env var for the key (default OPENAI_API_KEY / OPENROUTER_API_KEY / GROQ_API_KEY)")
    args = p.parse_args()
    source = args.source
    if args.source_file:
        source = args.source_file.read_text(encoding="utf-8")
    if not any([args.url, args.idea, args.concerns, source]):
        print("Need --url, --idea, --concerns, or --source-file.", file=sys.stderr)
        return 2
    default_base, default_model = PROVIDERS[args.provider]
    env_name = args.key_env or {
        "openai": "OPENAI_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
        "groq": "GROQ_API_KEY",
    }[args.provider]
    key = os.environ.get(env_name, "").strip()
    if not key:
        print(f"Set {env_name}. The key stays on your machine.", file=sys.stderr)
        return 2
    raw = chat(
        args.base or default_base,
        args.model or default_model,
        key,
        system_prompt(),
        user_payload(args.url, args.idea, args.concerns, source),
    )
    try:
        print(json.dumps(parse_json(raw), indent=2, ensure_ascii=False))
    except json.JSONDecodeError:
        print(raw)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
