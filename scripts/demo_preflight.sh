#!/usr/bin/env bash
# Everything the demo depends on, checked in one command.
#
# Written after a full end-to-end rehearsal found three things that a "looks fine" glance
# would have missed: a browser serving a cached front end, a graph that was up but never
# connected to, and an Act 1 that took 585s instead of 77s because the machine was busy.
# Re-exec natively if we landed under Rosetta. `scripts/e2e.sh` has carried this guard
# for a while and this script was written without it -- so its first full run reported the
# LLM key dead, slither missing and numpy broken, none of which was true. On an Apple
# Silicon Mac with an Intel Homebrew, /usr/local/bin/bash is x86_64-only and shadows
# Apple's universal /bin/bash; every universal2 child inherits x86_64, and .venv/bin/python
# then cannot load the arm64 wheels it was installed with.
if [ "$(uname -s)" = "Darwin" ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ]; then
  exec arch -arm64 /bin/bash "$0" "$@"
fi

cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
# Slither shells out to `solc` by name, so the venv's bin must be on PATH.
export PATH="$PWD/.venv/bin:$PATH"
pass=0; fail=0; warn=0
# Sampled before this script does anything. Measured at the end it reports the load *this
# script just created* -- graph_tour twice, frontier and retrieve are not cheap -- so it
# warned on every run regardless of the machine, which is how a warning gets ignored.
load=$(uptime | sed 's/.*averages*: //' | awk '{print $1}' | tr -d ',')
chk() {
  local out
  if out=$(eval "$2" 2>&1); then printf '  \033[32mPASS\033[0m  %s\n' "$1"; pass=$((pass+1))
  else
    printf '  \033[31mFAIL\033[0m  %s\n' "$1"; fail=$((fail+1))
    # The last lines of the failure, indented. A pre-flight that says only "FAIL" makes
    # you re-run the command by hand to learn anything, which is the moment you least
    # want to be improvising.
    printf '        %s\n' "$(printf '%s' "$out" | tail -3)"
  fi
}

echo "── services ──"
# No Docker check. The graph used to live in a container and Docker Desktop's VM burned
# ~3 cores at idle to serve a container using 2.4% -- which is what turned a 77s Act 1 into
# a 585s one. The same database now runs natively, so what matters is that *a* graph is up
# with its code layer, not how it is hosted.
chk "graph up with code layer" "$PY -c \"from solsmith.kg.store import GraphStore; s=GraphStore(); n,_=s.counts(); assert sum(n.get(k,0) for k in ('Contract','Function','StateVar','Modifier'))>200000; s.close()\""
# The UI itself, not the server root. The root answers 200 with or without a Browser, so this
# check passed every morning on a Neo4j that has none: the Homebrew 2026.07 build ships no
# Browser and /browser/ answers 403. Act 0 step 3 is optional, so a missing UI warns.
if curl -sf -o /dev/null http://localhost:7474/browser/; then
  printf '  \033[32mPASS\033[0m  %s\n' "neo4j browser UI"; pass=$((pass+1))
else
  printf '  \033[33mWARN\033[0m  %s\n' "neo4j browser UI not served -- skip Act 0 step 3; graph_tour.py shows the same"; warn=$((warn+1))
fi
chk "demo server"             "curl -sf -o /dev/null http://127.0.0.1:8000/"
# GET, not HEAD: FastAPI does not put custom headers on a HEAD response, so `curl -I`
# reports this as missing when it is present. That false failure cost a real diagnosis.
chk "front end is uncacheable" "curl -s -D- -o /dev/null http://127.0.0.1:8000/ | grep -qi no-store"
# Three probes, not one: the daily cap is enforced loosely and a single request can slip
# through after it trips, so one probe passed and the next minute's demo failed.
chk "LLM quota alive"         "$PY scripts/llm_quota_check.py"
chk "graph backup on disk"    "ls .neo4j/backup/neo4j-*.dump"

echo "── act 0 commands ──"
chk "graph_report.py"         "$PY scripts/graph_report.py"
chk "graph_tour.py"           "$PY scripts/graph_tour.py"
chk "tour shows the conflict" "$PY scripts/graph_tour.py 2>/dev/null | grep -q vuln.cei_reorder"
chk "frontier"                "$PY -m solsmith.cli frontier fixtures/Vault.sol --steps 5"
chk "retrieve --neo4j"        "$PY -m solsmith.cli retrieve fixtures/Vault.sol --index .kgindex --neo4j"
# What the script tells you to say, not only that the command exits 0. Every check above
# passed on the morning the frontier step's claim had been false for two weeks.
chk "frontier moves"          "$PY -m solsmith.cli frontier fixtures/Staking.sol --steps 5 2>/dev/null | grep -A6 'Staking.claim' | grep -q storage_to_memory_cache"

echo "── act 1 refusals ──"
# Neither needs the model, so a dead key cannot excuse a missing one.
chk "lock-out refused"        "$PY -m solsmith.cli optimise fixtures/hacked/WhaleGiveaway1.sol --patcher deterministic --out workdir/preflight.sol 2>/dev/null | grep -q 'honest caller was locked out'"
chk "tier 3 refuses"          "$PY -m solsmith.cli optimise fixtures/hacked/EtherLotto.sol --patcher deterministic --out workdir/preflight.sol 2>/dev/null | grep -q 'tier 3 proved'"

echo "── act 3 commands ──"
chk "funnel"                  "$PY -c \"import json;json.load(open('rq1-smartbugs-deterministic.json'))['summary']['funnel']\""
chk "rq4 table"               "grep -A2 shipped rq4-unchecked/rq4-table.md"

echo "── machine ──"
if awk "BEGIN{exit !($load < 5)}"; then
  printf '  \033[32mPASS\033[0m  load was %s before this ran (Act 1 ~59s)\n' "$load"; pass=$((pass+1))
else
  printf '  \033[33mWARN\033[0m  load is %s — Act 1 can take minutes; wait or close things\n' "$load"; warn=$((warn+1))
fi

echo
printf '  %d passed, %d failed, %d warning\n' "$pass" "$fail" "$warn"
[ "$fail" -eq 0 ]
