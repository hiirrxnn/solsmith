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

# Re-exec natively if we landed under Rosetta. On an Apple Silicon Mac with an Intel
# Homebrew, /usr/local/bin/bash is x86_64-only and shadows Apple's universal /bin/bash,
# so `env bash` runs translated and every universal2 child -- including any Python that
# follows -- inherits x86_64 and cannot load its arm64 wheels. `uname -m` is no help
# here: it reports x86_64 under translation too.
if [ "$(uname -s)" = "Darwin" ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ]; then
  exec arch -arm64 /bin/bash "$0" "$@"
fi

DEST="${1:-corpus}"
mkdir -p "$DEST"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

echo "fetching @openzeppelin/contracts into $DEST/openzeppelin ..."
(cd "$tmp" && npm init -y >/dev/null 2>&1 && npm install --silent @openzeppelin/contracts)
rm -rf "${DEST:?}/openzeppelin"
cp -R "$tmp/node_modules/@openzeppelin/contracts" "$DEST/openzeppelin"

# SmartBugs-curated: 143 contracts annotated by vulnerability class. This is the half
# OpenZeppelin cannot supply -- 7.4% of its functions carry the reentrancy shape against
# OpenZeppelin's 0.7% -- and the directory names are real relevance labels, which is what
# makes scripts/eval_retrieval.py's labelled metric possible at all.
#
# Almost every file is Solidity 0.4.x, so ingestion needs legacy compilers:
#   solc-select install 0.4.25 0.4.26 0.5.17
# `kg/corpus.py` dispatches on each file's pragma; without them these are all skipped.
echo "fetching smartbugs-curated into $DEST/smartbugs ..."
git clone --depth 1 -q https://github.com/smartbugs/smartbugs-curated.git "$tmp/sbc"
rm -rf "${DEST:?}/smartbugs"
cp -R "$tmp/sbc/dataset" "$DEST/smartbugs"
# Declares that the immediate subdirectories are class names. Without it the corpus is
# ingested unlabelled -- see kg/corpus.label_for.
touch "$DEST/smartbugs/.labels"

# SmartBugs-wild: 47,398 contracts scraped from Etherscan. This is the population
# SCPatcher builds its graph from -- they use 5,000 of it -- and it is what makes Global
# Usage Frequency mean anything. On OpenZeppelin plus SmartBugs-curated the busiest
# construction appears 31 times, which is not a community-validation signal; at this
# scale `SafeMath.sub` appears 1,566 times and `owner = msg.sender` 870.
#
# 1.1 GB, so it is fetched with a sparse blobless clone and sampled rather than ingested
# whole. WILD=0 skips it; WILD=<n> takes a different sample size.
WILD="${WILD:-5000}"
if [ "$WILD" != "0" ]; then
  echo "fetching smartbugs-wild (sampling $WILD) into $DEST/etherscan ..."
  git clone --depth 1 --filter=blob:none --sparse -q \
      https://github.com/smartbugs/smartbugs-wild.git "$tmp/wild"
  (cd "$tmp/wild" && git sparse-checkout set contracts)
  rm -rf "${DEST:?}/etherscan"; mkdir -p "$DEST/etherscan"
  # Size-bounded: a handful of generated monsters cost more to compile than they teach.
  find "$tmp/wild/contracts" -name '*.sol' -size -200k | head -"$WILD" | \
      while read -r f; do cp "$f" "$DEST/etherscan/"; done
fi

echo "$(find "$DEST" -name '*.sol' | wc -l | tr -d ' ') .sol files in $DEST"
echo "next: python -m solsmith.cli index --corpus $DEST --jobs 6"
