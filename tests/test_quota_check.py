"""The demo pre-flight's quota check must not pass by luck.

The free tier's daily cap is enforced loosely: after it trips, an occasional request
still gets through, and a single-probe check passed three minutes before the identical
command failed. These drive `scripts/llm_quota_check.py` against a fake client.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import llm_quota_check


class _Client:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        outer = self

        class _Completions:
            def create(self, **_kw):
                result = outer.outcomes.pop(0)
                if isinstance(result, Exception):
                    raise result
                return result

        self.chat = type("Chat", (), {"completions": _Completions()})()


@pytest.fixture
def client(monkeypatch):
    from solsmith.config import CONFIG

    original = CONFIG.llm.api_key
    object.__setattr__(CONFIG.llm, "api_key", original or "test-key")

    def install(outcomes):
        import openai
        monkeypatch.setattr(openai, "OpenAI", lambda **_kw: _Client(outcomes))
    yield install
    object.__setattr__(CONFIG.llm, "api_key", original)


def test_a_lucky_first_probe_does_not_hide_a_spent_daily_quota(client, capsys):
    daily = RuntimeError("429 ... 'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-"
                         "FreeTier' ... 'model': 'gemini-3.5-flash-lite'")
    client([object(), daily, object()])
    assert llm_quota_check.main() == 1
    out = capsys.readouterr().out
    assert "daily quota spent" in out and "resets at" in out
    assert "gemini-3.5-flash-lite" in out, "the resolved model was not named"


def test_three_answered_probes_pass(client, capsys):
    client([object(), object(), object()])
    assert llm_quota_check.main() == 0
