#!/usr/bin/env python3
"""Is there LLM quota for a demo right now? Exit 0 if yes, 1 with the reason if not.

One tiny request was not enough to answer that. Google enforces the free tier's daily
cap loosely: after `GenerateRequestsPerDayPerProjectPerModel-FreeTier` trips, an
occasional request still gets through, so a single probe passed at 00:42 and the same
command failed at 00:45 -- and a pre-flight that passes by luck waves through a demo that
then fails on stage. Three probes, any daily-cap refusal fails, and the refusal says when
the quota comes back in local time, because it resets at *Pacific* midnight.
"""
from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROBES = 3


def next_reset_local() -> str:
    pacific = ZoneInfo("America/Los_Angeles")
    now = datetime.now(pacific)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone().strftime("%H:%M %Z (%a)")


def main() -> int:
    from openai import OpenAI

    from solsmith.config import CONFIG

    if not CONFIG.llm.api_key:
        print("no SOLSMITH_LLM_API_KEY in .env")
        return 1
    client = OpenAI(base_url=CONFIG.llm.base_url, api_key=CONFIG.llm.api_key, max_retries=0,
                    timeout=30)
    for _ in range(PROBES):
        try:
            client.chat.completions.create(model=CONFIG.llm.model, max_tokens=1,
                                           messages=[{"role": "user", "content": "ok"}])
        except Exception as exc:                                     # noqa: BLE001
            text = str(exc)
            if re.search(r"PerDay|per day", text, re.IGNORECASE):
                resolved = re.findall(r"'model':\s*'([^']+)'", text)
                via = f" ({CONFIG.llm.model} -> {resolved[0]})" if resolved else ""
                print(f"daily quota spent{via}; it resets at {next_reset_local()}. "
                      f"Use the deterministic patcher until then.")
            else:
                print(f"{type(exc).__name__}: {text[:200]}")
            return 1
    print(f"{PROBES}/{PROBES} probes answered")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
