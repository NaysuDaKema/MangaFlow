# Example WASM plugin (`example_wasm`)

A reference source plugin that implements the sandbox ABI from
[`docs/CONTRACTS.md`](../../docs/CONTRACTS.md) §4.2/§4.3. It is a **stub**: it answers
with canned data and only ever talks to `example.org`.

| File | Role |
|---|---|
| `manifest.json` | manifest (§4.1) — `integrityHash` is the sha256 of `module.wasm` |
| `module.wat` | canonical source, WebAssembly Text |
| `build.py` | assembles `module.wat` → `module.wasm` (no toolchain beyond `wasmtime`) |
| `module.wasm` | build artifact, installed by the host |
| `assembly/index.ts` | the same plugin in AssemblyScript (alternative build) |

## Build (no Rust/Node needed)

```bash
pip install wasmtime
python plugins/example_wasm/build.py            # writes module.wasm
python plugins/example_wasm/build.py --check     # verify the ABI, write nothing
python plugins/example_wasm/build.py --hash      # print sha256:<hex> for manifest.json
```

`build.py` refuses to emit a module that imports anything outside the `mangaflow`
module or that misses one of `memory`, `mf_alloc`, `mf_free`, `mf_call`,
`mf_result_len`.

**After every rebuild the module bytes change, so `manifest.json` must be refreshed:**

```bash
python plugins/example_wasm/build.py --hash
# copy the printed sha256:<hex> into manifest.json -> integrityHash
```

The host verifies that hash at install *and* at every enable, so a stale value is not a
warning — installation fails with `409 integrity_mismatch`.

## Build with AssemblyScript (alternative, not used by the test suite)

```bash
npm i --no-save assemblyscript
npx asc plugins/example_wasm/assembly/index.ts \
    --outFile plugins/example_wasm/module.wasm \
    --runtime stub --exportRuntime --use abort= --optimize
```

Then refresh `integrityHash` as above. The AssemblyScript port is kept in sync with
`module.wat` by hand and is **not** compiled or tested in this repository — the
authoritative artifact is the WAT module.

## Install and enable

```bash
curl -X POST http://localhost:8000/api/v1/plugins/install \
  -F manifest=@plugins/example_wasm/manifest.json \
  -F module=@plugins/example_wasm/module.wasm
curl -X POST http://localhost:8000/api/v1/plugins/example_wasm/enable
```

Or point `MANGAFLOW_PLUGINS_DIR` at a copy of this directory and let the host discover
it:

```bash
mkdir -p ./data/plugins
cp -r plugins/example_wasm ./data/plugins/
```

## What it demonstrates

* the four exports (`mf_alloc`, `mf_free`, `mf_call`, `mf_result_len`) and the
  `{"ok":true,"data":...}` / `{"ok":false,"error":{...}}` envelope;
* method dispatch on `search | getTitle | getChapters | getPages | latest | newTitles |
  manifest | health`;
* the **only** network path a plugin has — `mangaflow.fetch("GET",
  "https://example.org/")` — which the host checks against `allowedDomains`, the
  per-plugin rate limit and the response-size limit before sending anything;
* a bump allocator that returns `0` when the host memory limit blocks growth (the host
  turns that into `plugin_out_of_memory` and marks the plugin `degraded`).
