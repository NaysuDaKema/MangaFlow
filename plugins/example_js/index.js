// MangaFlow example JS plugin (runtime: "js").
//
// Contract: docs/CONTRACTS.md section 4.5.
//
// This file is executed by QuickJS *compiled to WebAssembly*, inside the same
// wasmtime sandbox as a WASM plugin (D-01). There is no JavaScript engine in the
// Python process, so the plugin:
//
//   * has no `require`, no `process`, no `fs`, no timers and no `eval`;
//   * reaches the network only through `mangaflow.fetch`, which the host validates
//     against `allowedDomains` before the request is sent;
//   * reachable API: mangaflow.fetch / log / now / cache / config / random.
//
// The plugin is a stub: canned data, example.org only.

const BASE = "https://example.org";

function title(id, name) {
  return {
    native_id: id,
    title: name,
    alt_titles: [],
    cover_url: BASE + "/covers/" + id + ".jpg",
    type: "manga",
    status: "ongoing",
    year: 2024,
    original_language: "en",
    genres: ["action"],
    tags: [],
    authors: ["Example Author"],
    artists: [],
    chapters_count: 1,
    description: "Stub entry served by the bundled example JS plugin.",
    source_url: BASE + "/title/" + id,
    external_ids: { example: id },
  };
}

globalThis.mangaflow_handlers = {
  async search(query, filters) {
    const greeting = mangaflow.config.get("greeting") || "hi";
    mangaflow.log("info", "search: " + query + " (" + greeting + ")");
    // The only way out: the host proxy checks allowedDomains, the rate limit and
    // the response-size limit before anything is sent.
    const response = await mangaflow.fetch(
      "GET",
      BASE + "/search?q=" + encodeURIComponent(query || "")
    );
    const status = response && response.status ? response.status : 0;
    const cached = mangaflow.cache.get("search:" + query);
    if (!cached) {
      mangaflow.cache.set("search:" + query, String(status));
    }
    const items = [title("example-1", "Example Title (stub)")];
    return { items: items, total: items.length, page: (filters && filters.page) || 1, has_more: false };
  },

  async getTitle(id) {
    return title(id || "example-1", "Example Title (stub)");
  },

  async getChapters(titleId) {
    return {
      items: [
        {
          native_id: titleId + "-ch1",
          title_id: titleId,
          number: 1,
          volume: 1,
          title: "Chapter 1",
          language: "en",
          pages_count: 2,
          published_at: "2024-01-01T00:00:00Z",
        },
      ],
      total: 1,
      page: 1,
      has_more: false,
    };
  },

  async getPages(chapterId) {
    return {
      items: [
        { index: 0, url: BASE + "/pages/" + chapterId + "/1.png", width: 800, height: 1200 },
        { index: 1, url: BASE + "/pages/" + chapterId + "/2.png", width: 800, height: 1200 },
      ],
    };
  },

  async latest(page) {
    return { items: [title("example-1", "Example Title (stub)")], total: 1, page: page || 1 };
  },

  async newTitles(page) {
    return { items: [title("example-1", "Example Title (stub)")], total: 1, page: page || 1 };
  },

  async health() {
    host_ping();
    return { ok: true, name: "example_js", now: mangaflow.now() };
  },
};

function host_ping() {
  // Demonstrates the random/config surface without touching anything sensitive.
  const token = mangaflow.random(8);
  mangaflow.log("debug", "health probe, random bytes: " + token.length);
}
