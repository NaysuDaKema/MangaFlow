# Bundled plugin examples

Nothing in this directory is loaded automatically, and **no example contacts a real
site**: every network call goes to `example.org`, which the host only allows because the
manifest says so.

| Plugin | Runtime | Build |
|---|---|---|
| [`example_wasm/`](example_wasm/README.md) | `wasm` | `python plugins/example_wasm/build.py` (uses `wasmtime.wat2wasm`, no toolchain) |
| [`example_js/`](example_js/README.md) | `js` | no build for the plugin; needs a QuickJS-in-WASM runtime artifact |

Full documentation of the sandbox, the manifest, the lifecycle and the network proxy:
[`docs/plugins.md`](../docs/plugins.md).

## Layout expected by the host

Installed plugins live under `MANGAFLOW_PLUGINS_DIR` (default `./data/plugins`), one
directory per plugin id:

```
data/plugins/
  example_wasm/
    manifest.json
    module.wasm
  example_js/
    manifest.json
    index.js
  runtime/
    quickjs.wasm        # only needed for runtime: "js"
```

Plugins are installed through the API (`POST /plugins/install`), which validates the
manifest and the module hash and copies both files into that layout:

```bash
curl -X POST http://localhost:8000/api/v1/plugins/install \
  -F manifest=@plugins/example_wasm/manifest.json \
  -F module=@plugins/example_wasm/module.wasm
curl -X POST http://localhost:8000/api/v1/plugins/example_wasm/enable
curl http://localhost:8000/api/v1/plugins/example_wasm/audit
```

`integrityHash` in every `manifest.json` here is the real sha256 of the shipped module.
Rebuild a module and you must refresh it (`build.py --hash`); a mismatch is rejected with
`409 integrity_mismatch` at install and at every enable.
