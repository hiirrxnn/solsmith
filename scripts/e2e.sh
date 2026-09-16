#!/usr/bin/env bash
# End-to-end smoke run: every stage of the pipeline, in the order a user meets them.
#
# This is a *wiring* check, not an experiment. It answers "does the whole thing still
# run" -- which is a different question from "are the numbers good", and one that unit
# tests cannot answer, because the parts that break in practice are the seams: Slither
# against a real solc, Foundry against a scaffolded project, the driver against a live
# database. Each stage prints PASS or FAIL and the script exits non-zero if any failed.
#
#   scripts/e2e.sh              # everything available
#   NEO4J=0 scripts/e2e.sh      # skip the graph stages
#   FORGE=0 scripts/e2e.sh      # skip the stages that need a Foundry toolchain
set -uo pipefail

# Re-exec natively if we landed under Rosetta.
#
# On an Apple Silicon Mac with an Intel Homebrew installed, /usr/local/bin/bash is an
# x86_64-only binary and shadows Apple's universal /bin/bash on PATH. `env bash` picks
# it, macOS runs it under Rosetta, and every universal2 child inherits x86_64 -- which
# includes .venv/bin/python. The interpreter then cannot load the arm64 wheels it was
# installed with, and numpy, pydantic and slither all fail at import with an
# "incompatible architecture" error that says nothing about the shell that caused it.
if [ "$(uname -s)" = "Darwin" ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ]; then
  exec arch -arm64 /bin/bash "$0" "$@"
fi

cd "$(dirname "$0")/.."

PY="${PY:-.venv/bin/python}"
# Slither shells out to `solc` by name, so the venv's bin has to be reachable. A shell
# that has not activated the venv finds no compiler and every Slither-backed stage fails
# with "No such file or directory: 'solc'" -- which reads as a broken pipeline rather
# than an unset PATH.
case ":$PATH:" in
  *":$PWD/.venv/bin:"*) ;;
  *) PATH="$PWD/.venv/bin:$PATH"; export PATH ;;
esac
INDEX="${INDEX:-.kgindex}"
NEO4J="${NEO4J:-1}"
FORGE="${FORGE:-1}"
LOG="${LOG:-$(mktemp -d)/e2e}"
mkdir -p "$LOG"

pass=0; fail=0; skip=0
stage() {
  local name="$1"; shift
  local out="$LOG/${name//[^a-zA-Z0-9]/_}.log"
  printf '  %-34s' "$name"
  if "$@" >"$out" 2>&1; then
    printf '\033[32mPASS\033[0m\n'; pass=$((pass+1))
  else
    printf '\033[31mFAIL\033[0m  (%s)\n' "$out"; fail=$((fail+1))
    tail -15 "$out" | sed 's/^/      | /'
  fi
}
skipped() { printf '  %-34s\033[2mSKIP\033[0m  (%s)\n' "$1" "$2"; skip=$((skip+1)); }

echo
echo "── unit ──"
stage "pytest"                      "$PY" -m pytest -q

echo
echo "── pattern layer (no database, no toolchain) ──"
stage "patterns: library validates" "$PY" -m solsmith.cli patterns
# The documents claim to be generated from the committed artefacts. This is the stage
# that makes that a fact rather than an intention: it regenerates every marked block and
# fails if any of them differs from what is checked in. Three tables had silently drifted
# before it existed, one of them into a figure that contradicted the paragraph beside it.
stage "docs match the artefacts"    "$PY" scripts/results_table.py --check
stage "analyse: Staking.sol"        "$PY" -m solsmith.cli analyse fixtures/Staking.sol
stage "frontier: alpha sweep"       "$PY" -m solsmith.cli frontier fixtures/Staking.sol

echo
echo "── code layer (needs $INDEX) ──"
if [ -d "$INDEX" ]; then
  stage "retrieve: index only"      "$PY" -m solsmith.cli retrieve fixtures/Staking.sol --index "$INDEX"
  stage "eval_retrieval: intrinsic" "$PY" scripts/eval_retrieval.py "$INDEX"
else
  skipped "retrieve"                "no $INDEX -- run: solsmith index --corpus corpus"
  skipped "eval_retrieval"          "no $INDEX"
fi

echo
echo "── graph layer (needs Neo4j) ──"
# The driver connects lazily, so constructing a GraphStore succeeds against a database
# that is not running -- the probe has to issue a query. Without that these stages FAIL
# on an unreachable Neo4j instead of skipping, which reports an absent dependency as a
# broken pipeline.
neo4j_up() {
  "$PY" - <<'PROBE' 2>/dev/null
from solsmith.kg.store import GraphStore
s = GraphStore()
with s.session() as sess:
    sess.run("RETURN 1").single()
s.close()
PROBE
}

code_layer_nodes() {
  "$PY" - <<'PROBE' 2>/dev/null || echo 0
from solsmith.kg.store import GraphStore
s = GraphStore()
with s.session() as sess:
    print(sess.run("MATCH (n) WHERE n:Contract OR n:Function OR n:StateVar "
                   "OR n:Modifier RETURN count(n) AS n").single()["n"])
s.close()
PROBE
}

if [ "$NEO4J" = "1" ] && neo4j_up; then
  # Two Neo4j instances on this machine bind 7687 and only one carries the code graph.
  # Reporting its absence as a failed stage makes this script red on every run against
  # the pattern-only one, and a check that is always red is a check nobody reads.
  if [ "$(code_layer_nodes)" -gt 0 ]; then
    stage "graph: counts"           "$PY" scripts/graph_report.py
  else
    skipped "graph: counts"         "pattern-layer-only graph; the code layer is in the Docker instance"
  fi

  # `optimise` records an Instance per accepted round, so the portable priors file
  # drifts from the graph through ordinary use -- silently, since it only matters on
  # machines with no database. That is what this stage is for, and it still fails on it.
  #
  # Exit 2 is the other thing: the graph holds *fewer* observations than the file, which
  # means it is not the graph these priors came from -- a fresh database, or one wiped
  # between ablation arms. An environment mismatch is not a stale file, and treating
  # every fresh machine as a failure is how a suite trains people to ignore it.
  printf '  %-34s' "priors: mirror in sync"
  # Exit code captured explicitly: inside `if cmd; then ... elif [ $? -eq 2 ]` the `$?`
  # belongs to the `if` test, not to cmd, and the branch silently never fires.
  "$PY" scripts/sync_priors.py --check >"$LOG/priors__mirror_in_sync.log" 2>&1
  rc=$?
  if [ $rc -eq 0 ]; then
    printf '\033[32mPASS\033[0m\n'; pass=$((pass+1))
  elif [ $rc -eq 2 ]; then
    printf '\033[2mSKIP\033[0m  (%s)\n' "graph holds fewer observations than .ess-priors.json"
    skip=$((skip+1))
  else
    printf '\033[31mFAIL\033[0m  (%s)\n' "$LOG/priors__mirror_in_sync.log"; fail=$((fail+1))
    tail -15 "$LOG/priors__mirror_in_sync.log" | sed 's/^/      | /'
  fi
  if [ -d "$INDEX" ]; then
    stage "retrieve: graph-enriched" "$PY" -m solsmith.cli retrieve fixtures/Staking.sol --index "$INDEX" --neo4j
  fi
else
  skipped "graph"                   "no reachable Neo4j at bolt://localhost:7687"
fi

echo
echo "── dual loop (needs Foundry + solc) ──"
if [ "$FORGE" = "1" ] && command -v forge >/dev/null 2>&1; then
  # `optimise` exits 2 when every round that reached the verifier returned tier=NONE.
  # Without that these stages passed while the harness would not compile and nothing was
  # being verified at all -- exit 0 meant "ran", not "checked anything".
  stage "optimise: Staking.sol"     "$PY" -m solsmith.cli optimise fixtures/Staking.sol \
      --patcher deterministic --report "$LOG/optimise-staking.json"
  stage "optimise: Vault.sol"       "$PY" -m solsmith.cli optimise fixtures/Vault.sol \
      --patcher deterministic --report "$LOG/optimise-vault.json"
  stage "validate_measurement"      "$PY" scripts/validate_measurement.py bench/vault
else
  skipped "optimise"                "forge not on PATH"
  skipped "validate_measurement"    "forge not on PATH"
fi

echo
echo "── ${pass} passed, ${fail} failed, ${skip} skipped ──"
echo "   logs: $LOG"
echo
[ "$fail" -eq 0 ]
