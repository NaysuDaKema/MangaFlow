// MangaFlow example plugin in AssemblyScript - the same ABI as ../module.wat.
//
// Not compiled in this repository: the tested reference artifact is the hand-written
// WebAssembly Text module assembled by ../build.py (zero toolchain). Keep both in sync
// if you change the plugin, or delete this file and treat module.wat as canonical.
//
// Build (needs Node.js, not used by the test suite):
//     npm i --no-save assemblyscript
//     npx asc assembly/index.ts \
//         --outFile module.wasm \
//         --runtime stub --exportRuntime --use abort= --optimize
// The result must export memory, mf_alloc, mf_free, mf_call, mf_result_len and may
// import only from the "mangaflow" module (docs/CONTRACTS.md 4.2/4.3).

// ---------------------------------------------------------------- host imports
@external("mangaflow", "fetch")
declare function hostFetch(
  methodPtr: usize, methodLen: usize,
  urlPtr: usize, urlLen: usize,
  optsPtr: usize, optsLen: usize
): usize;

@external("mangaflow", "log")
declare function hostLog(level: i32, ptr: usize, len: usize): void;

@external("mangaflow", "now_ms")
declare function hostNowMs(): i64;

@external("mangaflow", "config_get")
declare function hostConfigGet(keyPtr: usize, keyLen: usize): usize;

// -------------------------------------------------------------------- buffers
class BumpAllocator {
  private cursor: usize = 65536;

  alloc(size: usize): usize {
    const need = this.cursor + size;
    const have = memory.size() * 65536;
    if (need > have) {
      const pages = (need - have + 65535) / 65536;
      // Returns -1 when the host memory limit is hit; `mf_alloc` then returns 0 and
      // the host reports plugin_out_of_memory.
      if (memory.grow(<i32>pages) < 0) return 0;
    }
    const pointer = this.cursor;
    this.cursor = need;
    return pointer;
  }

  free(_ptr: usize, _len: usize): void {
    // The bump allocator never reuses memory; the instance is short-lived.
  }
}

const allocator = new BumpAllocator();

const SEARCH_JSON =
  '{"ok":true,"data":{"items":[{"native_id":"example-1","title":"Example Title (stub)",' +
  '"cover_url":"https://example.org/cover.jpg","type":"manga","status":"ongoing",' +
  '"year":2024,"original_language":"en","genres":["action"],"chapters_count":1,' +
  '"source_url":"https://example.org/title/example-1",' +
  '"external_ids":{"example":"example-1"}}],"total":1,"page":1,"has_more":false}}';
const HEALTH_JSON = '{"ok":true,"data":{"ok":true,"name":"example_wasm_as"}}';
const BAD_METHOD_JSON =
  '{"ok":false,"error":{"code":"bad_method","message":"unsupported method","retryable":false}}';
const UPSTREAM_URL = "https://example.org/";
const GET = "GET";

let resultLength: usize = 0;
let requestBuffer = "";

// ------------------------------------------------------------------ ABI glue
function slice(ptr: usize, len: usize): string {
  return String.UTF8.decodeUnsafe(ptr, len);
}

function methodOf(request: string): string {
  // {"method":"search",...} - the envelope is always compact, see the sandbox.
  const marker = '"method":"';
  const start = request.indexOf(marker);
  if (start < 0) return "";
  const rest = request.slice(start + marker.length);
  const end = rest.indexOf('"');
  return end < 0 ? rest : rest.slice(0, end);
}

function serve(payload: string): usize {
  const bytes = String.UTF8.encode(payload, false);
  resultLength = bytes.byteLength;
  const pointer = allocator.alloc(bytes.byteLength);
  if (pointer == 0) return 0;
  memory.copy(pointer, changetype<usize>(bytes), bytes.byteLength);
  return pointer;
}

function fetchDemo(): void {
  const method = String.UTF8.encode(GET, false);
  const url = String.UTF8.encode(UPSTREAM_URL, false);
  const methodPtr = allocator.alloc(method.byteLength);
  const urlPtr = allocator.alloc(url.byteLength);
  memory.copy(methodPtr, changetype<usize>(method), method.byteLength);
  memory.copy(urlPtr, changetype<usize>(url), url.byteLength);
  hostFetch(methodPtr, method.byteLength, urlPtr, url.byteLength, 0, 0);
}

export function mf_alloc(len: i32): usize {
  return allocator.alloc(<usize>len);
}

export function mf_free(ptr: usize, len: usize): void {
  allocator.free(ptr, len);
}

export function mf_result_len(): usize {
  return resultLength;
}

export function mf_call(reqPtr: usize, reqLen: usize): usize {
  requestBuffer = slice(reqPtr, reqLen);
  const method = methodOf(requestBuffer);
  hostLog(1, changetype<usize>(String.UTF8.encode("example_wasm_as: call", false)), 22);
  if (method == "health") return serve(HEALTH_JSON);
  if (method == "search" || method == "latest" || method == "newTitles") {
    fetchDemo();
    return serve(SEARCH_JSON);
  }
  return serve(BAD_METHOD_JSON);
}
