#!/usr/bin/env bash
# Fetch the code-layer corpus.
#
# SCPatcher builds its graph from 5,000 verified Etherscan contracts. That needs an API
# key and a long scrape, so the default corpus here is OpenZeppelin: ~226 files of real,
# widely-deployed Solidity, available without credentials.
#
# Note what this corpus is and is not. OpenZeppelin is a curated library of *safe*
# primitives -- 0.7% of its functions carry the reentrancy shape -- so it is a good
# source of correct idiom and a poor source of vulnerable exemplars. Retrieval quality
# for repair tasks is bounded by that, and widening the corpus is the fix.
set -euo pipefail

DEST="${1:-corpus}"
mkdir -p "$DEST"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "fetching @openzeppelin/contracts into $DEST/openzeppelin ..."
(cd "$tmp" && npm init -y >/dev/null 2>&1 && npm install --silent @openzeppelin/contracts)
rm -rf "${DEST:?}/openzeppelin"
cp -R "$tmp/node_modules/@openzeppelin/contracts" "$DEST/openzeppelin"

echo "$(find "$DEST" -name '*.sol' | wc -l | tr -d ' ') .sol files in $DEST"
echo "next: python -m solsmith.cli index --corpus $DEST"
