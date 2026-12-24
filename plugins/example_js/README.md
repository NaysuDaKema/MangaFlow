# Example JS plugin (`example_js`)

A reference plugin with `"runtime": "js"` (see
[`docs/CONTRACTS.md`](../../docs/CONTRACTS.md) §4.5 and decision **D-01**).

`index.js` is executed by **QuickJS compiled to WebAssembly**, inside the same
`wasmtime` sandbox as a WASM plugin. The Python process never interprets JavaScript
(`flutter_js`, PyMiniRacer and friends are explicitly rejected by D-01).

| File | Role |
|---|---|
| `manifest.json` | manifest (§4.1) — `integrityHash` is the sha256 of `index.js` |
| `index.js` | the plugin; defines `globalThis.mangaflow_handlers` |
| `build.py` | prints/refreshes the hash and runs the host's static checks |

## No build step for the plugin

```bash
python plugins/example_js/build.py --check      # static checks (no fs/require/eval/...)
python plugins/example_js/build.py --hash       # print sha256:<hex>
python plugins/example_js/build.py --write      # store the hash into manifest.json
```

## The runtime artifact is required

The JS engine itself is a WASM artifact that is **not** vendored here (it is a large
third-party build). Install one of:

* `MANGAFLOW_PLUGIN_QUICKJS_WASM=/path/to/quickjs.wasm`, or
* `<MANGAFLOW_PLUGINS_DIR>/runtime/quickjs.wasm`, or
* `backend/app/plugin_host/runtime/quickjs.wasm`.

The artifact must implement the plugin ABI (`mf_alloc`, `mf_free`, `mf_call`,
`mf_result_len`, `memory`) plus `mf_set_source`, the export through which the host
copies `index.js` into the guest's linear memory. It may import only from `mangaflow`
and `mangaflow_env`. Without the artifact the host answers
`503 sandbox_unavailable` — it never falls back to running JavaScript in Python.

Build sketch (quickjs-ng + wasi-sdk, `wasm32-wasi`):

```bash
git clone https://github.com/quickjs-ng/quickjs && cd quickjs
# add a small C shim that (1) evaluates the script received via mf_set_source,
# (2) exposes mangaflow.* as host imports, and (3) exports the ABI above
make CC="$WASI_SDK/bin/clang --target=wasm32-wasi" ...
cp quickjs.wasm "$MANGAFLOW_PLUGINS_DIR/runtime/quickjs.wasm"
```

The shim (C or Rust) is intentionally out of tree: the plugin host only defines the
contract it must satisfy, and the tests exercise that contract with a stub runtime
module so the plugin lifecycle, hash verification and isolation logic stay verifiable
without the multi-megabyte artifact.

## What the plugin may use

```js
globalThis.mangaflow_handlers = {
  async search(query, filters) {},
  async getTitle(id) {},
  async getChapters(titleId) {},
  async getPages(chapterId) {},
  async latest(page) {},
  async newTitles(page) {},
  async health() {},
};
```

Available: `mangaflow.fetch`, `mangaflow.log`, `mangaflow.now`, `mangaflow.cache`,
`mangaflow.config`, `mangaflow.random`. There is no `fs`, `require`, `process`, no
timers and no `eval`: `manifest.json` for an `example_js`-style plugin that uses them is
rejected at install time with `400 bad_request`.
