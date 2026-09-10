"""Every configuration field must have a consumer.

A knob in `solsmith/config.py` is a promise to the person who sets it. `ToolConfig.
solc_default` was declared, given a `SOLSMITH_SOLC_DEFAULT` environment override, listed
in `.env.example` -- and read by nothing, so setting it changed no behaviour and reported
no error. That is the same defect as `ContractResult.usd_cost` reading `$0.00` at every
alpha and `eval.ABLATIONS` listing seven arms with no runner: a name that is declared,
displayed, and wired to nothing.

Config is the one place this can be checked exhaustively without false positives. Every
field is a plain value read through attribute access, so "is it read anywhere in
`solsmith/` or `scripts/`" is exact -- unlike result rows, which are also populated by
`.extend()` and by positional construction and need judgement. Running the same idea over
dataclasses generally produced three false positives for every real finding; running it
here produced exactly one finding and no noise, which is why the guard is scoped this way
rather than made general and muted.

This is a static check on purpose. Importing `Config` and asserting each field is used
would need a live pipeline, and a knob that only matters on a path the tests do not take
is precisely the one that rots.
"""
from __future__ import annotations

import ast
import collections
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "solsmith" / "config.py"


def _declared() -> dict[str, tuple[str, int]]:
    """Every annotated field on every class in config.py, as name -> (class, line)."""
    out: dict[str, tuple[str, int]] = {}
    for node in ast.walk(ast.parse(CONFIG.read_text())):
        if isinstance(node, ast.ClassDef):
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    out[stmt.target.id] = (node.name, stmt.lineno)
    return out


def _attribute_reads() -> collections.Counter:
    """Attribute loads across the package and its scripts, excluding config.py itself.

    config.py is excluded because a field's own default expression and `__post_init__`
    mention it, which would make every field look consumed by its own declaration.
    """
    reads: collections.Counter = collections.Counter()
    for p in [*(ROOT / "solsmith").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")]:
        if p.resolve() == CONFIG.resolve():
            continue
        try:
            tree = ast.parse(p.read_text())
        except SyntaxError:                                    # pragma: no cover
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load):
                reads[n.attr] += 1
    return reads


def test_no_configuration_field_is_dead():
    reads = _attribute_reads()
    dead = {name: where for name, where in _declared().items() if reads[name] == 0}
    assert not dead, (
        "declared and read by nothing: "
        + ", ".join(f"{cls}.{n} (config.py:{ln})" for n, (cls, ln) in sorted(dead.items()))
        + ". Wire it to the code that should honour it, or delete it together with its "
          "line in .env.example -- a knob that silently does nothing is worse than a "
          "missing one, because the user believes the setting took effect."
    )


def test_env_example_offers_no_setting_the_code_ignores():
    """The other direction. `.env.example` is the documented surface, so a variable
    listed there and absent from `config.py` is a knob that never existed at all."""
    env = ROOT / ".env.example"
    if not env.exists():                                       # pragma: no cover
        return
    offered = {line.split("=", 1)[0].strip()
               for line in env.read_text().splitlines()
               if line.strip() and not line.lstrip().startswith("#") and "=" in line}
    # Scanned across the whole package, not just config.py: `SOLSMITH_MODEL_PRICES` is
    # read by `eval/cost.py`, which deliberately keeps pricing out of the pipeline's
    # configuration object. The question is whether *something* honours the variable,
    # not whether config.py owns it.
    known = {m for p in (ROOT / "solsmith").rglob("*.py")
             for m in re.findall(r"SOLSMITH_[A-Z0-9_]+", p.read_text())}
    stray = {v for v in offered if v.startswith("SOLSMITH_")} - known
    assert not stray, f".env.example offers variables config.py never reads: {sorted(stray)}"
