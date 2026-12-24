# `app/data` — shipped reference data

## `genres.json`

The only JSON catalog that ships with MangaFlow. It contains **no titles, no covers
and no third-party content** — just a genre dictionary so the client can render
filter chips in Russian and English:

```json
[{"id": "action", "name": "Action", "name_ru": "Экшен"}]
```

* `id` is the value accepted by `GET /catalog?genres=action,drama` (AND semantics)
  and returned by `GET /genres`.
* Adapters map their own upstream taxonomy onto these ids through
  `app.services.metadata.match_genre()`; unknown upstream tags are passed through
  as plain tags instead of breaking the filter.
* Add or rename entries freely — the file is read once per process
  (`metadata.load_genres()` is `lru_cache`d), so restart the backend after editing.

Nothing else belongs in this directory: runtime caches live in
`MANGAFLOW_CACHE_DIR` (default `backend/data/cache`, which is not shipped).
