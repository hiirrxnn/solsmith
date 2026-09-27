#!/usr/bin/env bash
# Bring the demo up from a cold machine: Neo4j, the web server, then the pre-flight.
#
# Neo4j is not a login service here, so a reboot leaves the demo with no graph and no
# server -- which is exactly what happened the night before the first demo, an hour after
# the pre-flight had passed. Each step is skipped when it is already up, so this is safe
# to run on a machine that is already demo-ready: it then only runs the pre-flight.
if [ "$(uname -s)" = "Darwin" ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ]; then
  exec arch -arm64 /bin/bash "$0" "$@"          # see demo_preflight.sh: the Rosetta trap
fi

cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
NEO4J=/opt/homebrew/opt/neo4j/bin/neo4j
mkdir -p workdir

# Polls until `$2` succeeds or `$3` seconds pass. Named for what it waits on, so a
# timeout says which service never came up rather than only that something did not.
wait_for() {
  local i
  for ((i = 0; i < $3; i++)); do
    if eval "$2" >/dev/null 2>&1; then echo "  up    $1 (${i}s)"; return 0; fi
    sleep 1
  done
  echo "  FAIL  $1 did not come up in $3s"; return 1
}

graph_ok="$PY -c \"from solsmith.kg.store import GraphStore; s=GraphStore(); s.counts(); s.close()\""

echo "── neo4j ──"
if eval "$graph_ok" >/dev/null 2>&1; then
  echo "  up    already running"
else
  "$NEO4J" start >/dev/null 2>&1 || { echo "  FAIL  $NEO4J start"; exit 1; }
  wait_for "neo4j (bolt)" "$graph_ok" 120 || exit 1
fi

echo "── demo server ──"
if curl -sf -o /dev/null http://127.0.0.1:8000/; then
  echo "  up    already serving http://127.0.0.1:8000"
else
  # nohup and its own log, so closing this terminal does not take the server with it.
  nohup "$PY" -m solsmith.cli serve > workdir/demo-server.log 2>&1 &
  wait_for "demo server" "curl -sf -o /dev/null http://127.0.0.1:8000/" 60 \
    || { tail -5 workdir/demo-server.log; exit 1; }
fi

echo
exec /bin/bash scripts/demo_preflight.sh
