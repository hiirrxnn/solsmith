# tools/

## `solc` + `solc-shim.js`

Slither needs a `solc` binary. The official ones are fetched from
`binaries.soliditylang.org`, which is unreachable behind some proxies (including the
environment this project was first built in). The npm `solc` package is the *same
compiler* built to WebAssembly, so `solc-shim.js` wraps it in the CLI surface
crytic-compile actually calls:

```
solc --version
solc --standard-json                     < input.json
solc <files...> --combined-json abi,ast,bin,bin-runtime,srcmap,srcmap-runtime,userdoc,devdoc,hashes
```

`--combined-json` is the one that matters — crytic-compile prefers it over
standard-json for a bare `.sol` target. The shim translates it to standard-json,
compiles, and reshapes the output back to combined-json's flatter layout
(`contracts["file.sol:Name"]`, `sources[file].AST`).

### Use

```bash
cd tools && npm install
export PATH="$PWD:$PATH"
solc --version        # -> Version: 0.8.20+commit.a1b79de6.Linux.g++
```

### Caveats

- Pinned to one compiler version (0.8.20). Multi-version work — which matters, since
  ESS evidence is version-weighted — needs either several solc-js installs with
  pragma-based dispatch, or a real `solc-select` on a machine with network access.
  This is why the `solc_lt_0_8_0` precondition has no fixture yet.
- Not a general solc replacement. Anything beyond the three invocations above exits 64.
- On a machine with a real `solc` on PATH, this directory is unused.
