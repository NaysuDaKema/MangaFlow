;; MangaFlow example plugin - reference implementation of the WASM sandbox ABI.
;;
;; Contract: docs/CONTRACTS.md sections 4.2 (exports) and 4.3 (imports).
;; Build:   python plugins/example_wasm/build.py     (needs only the `wasmtime` wheel)
;;          -> writes plugins/example_wasm/module.wasm
;;
;; The plugin is a stub: it never talks to a real site, only to example.org, and it
;; answers with canned JSON. What it does demonstrate is the *only* way a plugin can
;; reach the network - the host function `mangaflow.fetch`, which the host validates
;; against `allowedDomains` before any packet leaves the machine.
(module
  ;; ------------------------------------------------------------------ imports
  (import "mangaflow" "fetch" (func $fetch
    (param i32 i32 i32 i32 i32 i32) (result i32)))
  (import "mangaflow" "log" (func $log (param i32 i32 i32)))
  (import "mangaflow" "now_ms" (func $now_ms (result i64)))
  (import "mangaflow" "config_get" (func $config_get (param i32 i32) (result i32)))

  (memory (export "memory") 2)
  (global $bump (mut i32) (i32.const 65536))
  (global $result_len (mut i32) (i32.const 0))

  ;; Responses (NUL-terminated; `mf_result_len` counts up to the NUL byte).
  (data (i32.const 4096) "{\"ok\":true,\"data\":{\"items\":[{\"native_id\":\"example-1\",\"title\":\"Example Title (stub)\",\"alt_titles\":[\"Example\"],\"cover_url\":\"https://example.org/cover.jpg\",\"type\":\"manga\",\"status\":\"ongoing\",\"year\":2024,\"original_language\":\"en\",\"genres\":[\"action\"],\"tags\":[],\"authors\":[\"Example Author\"],\"artists\":[],\"chapters_count\":1,\"description\":\"Stub entry served by the bundled example plugin.\",\"source_url\":\"https://example.org/title/example-1\",\"external_ids\":{\"example\":\"example-1\"}}],\"total\":1,\"page\":1,\"has_more\":false}}")
  (data (i32.const 8192) "{\"ok\":true,\"data\":{\"native_id\":\"example-1\",\"title\":\"Example Title (stub)\",\"cover_url\":\"https://example.org/cover.jpg\",\"type\":\"manga\",\"status\":\"ongoing\",\"year\":2024,\"original_language\":\"en\",\"genres\":[\"action\"],\"chapters_count\":1,\"source_url\":\"https://example.org/title/example-1\",\"external_ids\":{\"example\":\"example-1\"}}}")
  (data (i32.const 12288) "{\"ok\":true,\"data\":{\"items\":[{\"native_id\":\"example-1-ch1\",\"title_id\":\"example-1\",\"number\":1,\"volume\":1,\"title\":\"Chapter 1\",\"language\":\"en\",\"pages_count\":2,\"published_at\":\"2024-01-01T00:00:00Z\"}],\"total\":1,\"page\":1,\"has_more\":false}}")
  (data (i32.const 16384) "{\"ok\":true,\"data\":{\"items\":[{\"index\":0,\"url\":\"https://example.org/pages/example-1/1.png\",\"width\":800,\"height\":1200},{\"index\":1,\"url\":\"https://example.org/pages/example-1/2.png\",\"width\":800,\"height\":1200}]}}")
  (data (i32.const 20480) "{\"ok\":true,\"data\":{\"ok\":true,\"name\":\"example_wasm\",\"apiVersion\":\"1.0\"}}")
  (data (i32.const 24576) "{\"ok\":true,\"data\":{\"id\":\"example_wasm\",\"name\":\"Example WASM Source\",\"version\":\"1.0.0\",\"apiVersion\":\"1.0\"}}")
  (data (i32.const 28672) "https://example.org/")
  (data (i32.const 29000) "GET")
  (data (i32.const 33000) "example_wasm: served a stub response")
  (data (i32.const 34000) "{\"ok\":false,\"error\":{\"code\":\"bad_method\",\"message\":\"unsupported method\",\"retryable\":false}}")

  ;; --------------------------------------------------------------- utilities
  ;; Length of a NUL-terminated region (memory is zero-filled after every segment).
  (func $strlen (param $ptr i32) (result i32)
    (local $n i32)
    (block $done
      (loop $loop
        (br_if $done
          (i32.eqz (i32.load8_u (i32.add (local.get $ptr) (local.get $n)))))
        (local.set $n (i32.add (local.get $n) (i32.const 1)))
        (br $loop)))
    local.get $n)

  ;; Publish a static response: set `mf_result_len` and return its pointer.
  (func $serve (param $base i32) (result i32)
    (global.set $result_len (call $strlen (local.get $base)))
    local.get $base)

  ;; Compare the request method name (the request JSON starts with
  ;; {"method":"...) against an 8-byte little-endian constant.
  (func $method_is (param $ptr i32) (param $want i64) (result i32)
    local.get $ptr
    i64.load offset=11 align=1
    local.get $want
    i64.eq)

  ;; GET https://example.org/ through the host proxy. The response is intentionally
  ;; ignored: the point is that this is the only network path a plugin has, and the
  ;; host checks allowedDomains (and the rate limit) before the request is sent.
  (func $fetch_demo
    i32.const 29000    ;; "GET"
    i32.const 3
    i32.const 28672    ;; "https://example.org/"
    i32.const 20
    i32.const 0
    i32.const 0
    call $fetch
    drop)

  ;; --------------------------------------------------------------- allocator
  ;; Bump allocator. `mf_alloc` returns 0 when the host memory limit cannot satisfy
  ;; the request; the host turns that into the `plugin_out_of_memory` failure.
  (func (export "mf_alloc") (param $len i32) (result i32)
    (local $ptr i32) (local $need i32) (local $have i32) (local $pages i32)
    global.get $bump
    local.set $ptr
    local.get $ptr
    local.get $len
    i32.add
    local.set $need
    memory.size
    i32.const 65536
    i32.mul
    local.set $have
    (if (i32.gt_u (local.get $need) (local.get $have))
      (then
        local.get $need
        local.get $have
        i32.sub
        i32.const 65535
        i32.add
        i32.const 65536
        i32.div_u
        local.set $pages
        (drop (memory.grow (local.get $pages)))))
    memory.size
    i32.const 65536
    i32.mul
    local.set $have
    (if (i32.gt_u (local.get $need) (local.get $have))
      (then (return (i32.const 0))))
    local.get $need
    global.set $bump
    local.get $ptr)

  ;; The bump allocator never reuses memory, so freeing is a no-op: an instance is
  ;; short-lived and its whole linear memory is released by the host.
  (func (export "mf_free") (param $ptr i32) (param $len i32)
    nop)

  (func (export "mf_result_len") (result i32)
    global.get $result_len)

  ;; ------------------------------------------------------------------ mf_call
  (func (export "mf_call") (param $req_ptr i32) (param $req_len i32) (result i32)
    (drop (call $now_ms))
    (call $log (i32.const 1) (i32.const 33000) (i32.const 36))
    (if (call $method_is (local.get $req_ptr) (i64.const 0x2c2268746c616568))
      (then (return (call $serve (i32.const 20480)))))   ;; 'health",'
    (if (call $method_is (local.get $req_ptr) (i64.const 0x656c746954746567))
      (then (return (call $serve (i32.const 8192)))))    ;; "getTitle"
    (if (call $method_is (local.get $req_ptr) (i64.const 0x7470616843746567))
      (then (return (call $serve (i32.const 12288)))))   ;; "getChapt"
    (if (call $method_is (local.get $req_ptr) (i64.const 0x7365676150746567))
      (then (return (call $serve (i32.const 16384)))))   ;; "getPages"
    (if (call $method_is (local.get $req_ptr) (i64.const 0x2c2274736574616c))
      (then                                            ;; 'latest",'
        call $fetch_demo
        (return (call $serve (i32.const 4096)))))
    (if (call $method_is (local.get $req_ptr) (i64.const 0x2c22686372616573))
      (then                                            ;; 'search",'
        call $fetch_demo
        (return (call $serve (i32.const 4096)))))
    (if (call $method_is (local.get $req_ptr) (i64.const 0x656c74695477656e))
      (then                                            ;; "newTitle"
        call $fetch_demo
        (return (call $serve (i32.const 4096)))))
    (if (call $method_is (local.get $req_ptr) (i64.const 0x74736566696e616d))
      (then (return (call $serve (i32.const 24576)))))   ;; "manifest"
    ;; Unknown method: answer with an ABI error object, never trap.
    (call $serve (i32.const 34000)))
)
