#!/usr/bin/env node
/**
 * solc shim over solc-js.
 *
 * Native solc binaries come from binaries.soliditylang.org, which is not reachable from
 * every environment (corporate proxies, air-gapped CI, this project's sandbox). The npm
 * `solc` package is the same compiler built to WebAssembly, so this wrapper exposes it
 * through the exact command-line surface crytic-compile -- and therefore Slither --
 * calls:
 *
 *     solc --version
 *     solc --standard-json                        < input.json
 *     solc <files...> --combined-json abi,ast,bin,bin-runtime,srcmap,srcmap-runtime,\
 *                                     userdoc,devdoc,hashes [--allow-paths a,b]
 *
 * The combined-json mode is the one that matters: crytic-compile prefers it over
 * standard-json when it detects a bare .sol target. We translate it to standard-json,
 * compile, and reshape the result back into combined-json's flatter layout.
 *
 * This is NOT a general solc replacement -- it implements what the analysis pipeline
 * uses and nothing more. On a machine with a real solc, put that on PATH instead and
 * this file goes unused.
 */
const fs = require('fs');
const path = require('path');

const SOLC_DIR = process.env.SOLSMITH_SOLCJS || path.join(__dirname, 'node_modules', 'solc');
let solc;
try {
  solc = require(SOLC_DIR);
} catch (e) {
  process.stderr.write(`solc-shim: cannot load solc-js from ${SOLC_DIR}\n`);
  process.exit(127);
}

const argv = process.argv.slice(2);
const rawVersion = solc.version();                  // 0.8.20+commit.a1b79de6.Emscripten.clang
const semver = rawVersion.match(/^(\d+\.\d+\.\d+)/)[1];
const commit = (rawVersion.match(/\+commit\.([0-9a-f]+)/) || [null, 'unknown'])[1];
const LONG_VERSION = `${semver}+commit.${commit}.Linux.g++`;

// ─────────────────────────────────────────────────────────────── arg parsing

function flagValue(name) {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : null;
}

const wantsVersion = argv.includes('--version');
const wantsStandardJson = argv.includes('--standard-json');
const combined = flagValue('--combined-json');
const optimize = argv.includes('--optimize');
const optimizeRuns = parseInt(flagValue('--optimize-runs') || '200', 10);
const viaIR = argv.includes('--via-ir');
const evmVersion = flagValue('--evm-version');

const roots = ['.'];
for (const flag of ['--allow-paths', '--base-path', '--include-path']) {
  const v = flagValue(flag);
  if (v) roots.push(...v.split(',').map(s => s.trim()).filter(Boolean));
}

// Positional .sol targets, plus remappings of the form `prefix=target`.
const sources = [];
const remappings = [];
for (let i = 0; i < argv.length; i++) {
  const a = argv[i];
  if (a.startsWith('-')) {
    // skip this flag's value if it takes one
    if (['--combined-json', '--allow-paths', '--base-path', '--include-path',
         '--optimize-runs', '--evm-version', '--output-dir'].includes(a)) i++;
    continue;
  }
  if (i > 0 && ['--combined-json', '--allow-paths', '--base-path', '--include-path',
                '--optimize-runs', '--evm-version', '--output-dir'].includes(argv[i - 1])) continue;
  if (a.endsWith('.sol')) sources.push(a);
  else if (a.includes('=')) remappings.push(a);
}

// ─────────────────────────────────────────────────────────────── import resolution

function findImport(importPath) {
  const candidates = [importPath];
  for (const r of remappings) {
    const [prefix, target] = r.split('=');
    if (importPath.startsWith(prefix)) {
      candidates.push(target + importPath.slice(prefix.length));
    }
  }
  for (const c of candidates) {
    for (const root of roots) {
      const p = path.resolve(root, c);
      if (fs.existsSync(p) && fs.statSync(p).isFile()) {
        try {
          return { contents: fs.readFileSync(p, 'utf8') };
        } catch (e) {
          return { error: `cannot read ${p}: ${e.message}` };
        }
      }
    }
  }
  return { error: `file not found: ${importPath}` };
}

function compile(input) {
  return JSON.parse(solc.compile(JSON.stringify(input), { import: findImport }));
}

function baseSettings(outputSelection) {
  const s = { outputSelection };
  if (optimize) s.optimizer = { enabled: true, runs: optimizeRuns };
  if (viaIR) s.viaIR = true;
  if (evmVersion) s.evmVersion = evmVersion;
  return s;
}

function fatalErrors(out) {
  return (out.errors || []).filter(e => e.severity === 'error');
}

function reportErrors(errs) {
  for (const e of errs) {
    process.stderr.write((e.formattedMessage || e.message || String(e)) + '\n');
  }
}

// ─────────────────────────────────────────────────────────────── modes

if (wantsVersion) {
  // Format matters -- crytic-compile parses the "Version:" line with a regex.
  process.stdout.write('solc, the solidity compiler commandline interface\n');
  process.stdout.write(`Version: ${LONG_VERSION}\n`);
  process.exit(0);
}

if (wantsStandardJson) {
  let input = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', c => { input += c; });
  process.stdin.on('end', () => {
    try {
      process.stdout.write(solc.compile(input, { import: findImport }));
      process.exit(0);
    } catch (e) {
      process.stdout.write(JSON.stringify({
        errors: [{ severity: 'error', type: 'ShimError', message: String((e && e.message) || e) }],
      }));
      process.exit(1);
    }
  });
  return;
}

if (combined !== null) {
  const want = new Set(combined.split(',').map(s => s.trim()).filter(Boolean));
  if (sources.length === 0) {
    process.stderr.write('solc-shim: --combined-json given but no .sol source files\n');
    process.exit(64);
  }

  const inputSources = {};
  for (const f of sources) {
    let resolved = null;
    for (const root of roots) {
      const p = path.resolve(root, f);
      if (fs.existsSync(p)) { resolved = p; break; }
    }
    if (!resolved) {
      process.stderr.write(`solc-shim: source not found: ${f}\n`);
      process.exit(66);
    }
    inputSources[f] = { content: fs.readFileSync(resolved, 'utf8') };
  }

  // Map combined-json field names onto standard-json outputSelection paths.
  const perContract = [];
  if (want.has('abi')) perContract.push('abi');
  if (want.has('bin')) perContract.push('evm.bytecode.object');
  if (want.has('bin-runtime')) perContract.push('evm.deployedBytecode.object');
  if (want.has('srcmap')) perContract.push('evm.bytecode.sourceMap');
  if (want.has('srcmap-runtime')) perContract.push('evm.deployedBytecode.sourceMap');
  if (want.has('userdoc')) perContract.push('userdoc');
  if (want.has('devdoc')) perContract.push('devdoc');
  if (want.has('hashes')) perContract.push('evm.methodIdentifiers');
  if (want.has('metadata')) perContract.push('metadata');
  if (perContract.length === 0) perContract.push('abi');

  const outputSelection = { '*': { '*': perContract } };
  if (want.has('ast') || want.has('compact-format')) outputSelection['*'][''] = ['ast'];

  let out;
  try {
    out = compile({ language: 'Solidity', sources: inputSources, settings: baseSettings(outputSelection) });
  } catch (e) {
    process.stderr.write(`solc-shim: compile threw: ${(e && e.message) || e}\n`);
    process.exit(1);
  }

  const errs = fatalErrors(out);
  if (errs.length) { reportErrors(errs); process.exit(1); }

  // Reshape: standard-json nests contracts under file; combined-json flattens to "file:Name".
  const result = { contracts: {}, sourceList: [], sources: {}, version: LONG_VERSION };
  for (const [file, contracts] of Object.entries(out.contracts || {})) {
    for (const [name, c] of Object.entries(contracts)) {
      const entry = {};
      if (want.has('abi')) entry.abi = c.abi;
      if (want.has('bin')) entry.bin = (c.evm && c.evm.bytecode && c.evm.bytecode.object) || '';
      if (want.has('bin-runtime')) {
        entry['bin-runtime'] = (c.evm && c.evm.deployedBytecode && c.evm.deployedBytecode.object) || '';
      }
      if (want.has('srcmap')) entry.srcmap = (c.evm && c.evm.bytecode && c.evm.bytecode.sourceMap) || '';
      if (want.has('srcmap-runtime')) {
        entry['srcmap-runtime'] = (c.evm && c.evm.deployedBytecode && c.evm.deployedBytecode.sourceMap) || '';
      }
      if (want.has('userdoc')) entry.userdoc = c.userdoc || {};
      if (want.has('devdoc')) entry.devdoc = c.devdoc || {};
      if (want.has('hashes')) entry.hashes = (c.evm && c.evm.methodIdentifiers) || {};
      if (want.has('metadata')) entry.metadata = c.metadata || '';
      result.contracts[`${file}:${name}`] = entry;
    }
  }
  for (const [file, s] of Object.entries(out.sources || {})) {
    result.sourceList.push(file);
    // combined-json capitalises the AST key; standard-json does not.
    result.sources[file] = { AST: s.ast, id: s.id };
  }

  process.stdout.write(JSON.stringify(result));
  process.exit(0);
}

process.stderr.write(`solc-shim: unsupported invocation: ${argv.join(' ')}\n`);
process.stderr.write('solc-shim: implements --version, --standard-json, --combined-json\n');
process.exit(64);
