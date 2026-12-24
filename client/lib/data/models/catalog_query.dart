/// `CatalogQuery` — the filter set of `GET /catalog` (`docs/API.md` §3).
class CatalogQuery {
  const CatalogQuery({
    this.q,
    this.source,
    this.type,
    this.status,
    this.originalLanguage,
    this.genres = const <String>[],
    this.tags = const <String>[],
    this.yearFrom,
    this.yearTo,
    this.sort = 'popular',
    this.page = 1,
    this.pageSize = 24,
  });

  final String? q;
  final String? source;

  /// `manga` | `manhwa` | `manhua`.
  final String? type;

  /// `ongoing` | `completed` | `hiatus` | `dropped` | `unknown`.
  final String? status;
  final String? originalLanguage;
  final List<String> genres;
  final List<String> tags;
  final int? yearFrom;
  final int? yearTo;

  /// `popular` | `latest` | `rating` | `title` | `chapters`.
  final String sort;
  final int page;
  final int pageSize;

  /// Copies with the given replacements.
  ///
  /// Nullable *text* filters are cleared by passing an empty string
  /// (`copyWith(type: '')`), since an empty filter value is meaningless; pass
  /// `clearYears: true` to null both year bounds, and `const []` to clear
  /// [genres]/[tags].
  CatalogQuery copyWith({
    String? q,
    String? source,
    String? type,
    String? status,
    String? originalLanguage,
    List<String>? genres,
    List<String>? tags,
    int? yearFrom,
    int? yearTo,
    bool clearYears = false,
    String? sort,
    int? page,
    int? pageSize,
  }) =>
      CatalogQuery(
        q: _orClear(q, this.q),
        source: _orClear(source, this.source),
        type: _orClear(type, this.type),
        status: _orClear(status, this.status),
        originalLanguage: _orClear(originalLanguage, this.originalLanguage),
        genres: genres ?? this.genres,
        tags: tags ?? this.tags,
        yearFrom: clearYears ? null : (yearFrom ?? this.yearFrom),
        yearTo: clearYears ? null : (yearTo ?? this.yearTo),
        sort: _orKeep(sort, this.sort),
        page: page ?? this.page,
        pageSize: pageSize ?? this.pageSize,
      );

  /// Query parameters for `GET /catalog`.
  ///
  /// Drops `null`s, empty strings and empty collections; `genres` and `tags`
  /// are joined with `,` (the backend expects CSV — `docs/API.md` §3).
  Map<String, dynamic> toQueryParameters() {
    final params = <String, dynamic>{};

    void putText(String key, String? value) {
      final raw = value?.trim();
      if (raw != null && raw.isNotEmpty) params[key] = raw;
    }

    void putCsv(String key, List<String> values) {
      final joined =
          values.map((v) => v.trim()).where((v) => v.isNotEmpty).join(',');
      if (joined.isNotEmpty) params[key] = joined;
    }

    putText('q', q);
    putText('source', source);
    putCsv('genres', genres);
    putCsv('tags', tags);
    putText('type', type);
    putText('status', status);
    if (yearFrom != null) params['year_from'] = yearFrom;
    if (yearTo != null) params['year_to'] = yearTo;
    putText('original_language', originalLanguage);
    putText('sort', sort);
    params['page'] = page;
    params['page_size'] = pageSize;
    return params;
  }

  /// `true` when only sort/pagination are set — i.e. no user filter is active.
  bool get isEmptyFilter => activeFilterCount == 0;

  /// Number of active user filters (sort and pagination excluded).
  int get activeFilterCount {
    var count = 0;
    if (_hasText(q)) count++;
    if (_hasText(source)) count++;
    if (_hasText(type)) count++;
    if (_hasText(status)) count++;
    if (_hasText(originalLanguage)) count++;
    if (genres.isNotEmpty) count++;
    if (tags.isNotEmpty) count++;
    if (yearFrom != null || yearTo != null) count++;
    return count;
  }
}

bool _hasText(String? value) => value != null && value.trim().isNotEmpty;

String? _orClear(String? next, String? current) {
  if (next == null) return current;
  return next.trim().isEmpty ? null : next;
}

String _orKeep(String? next, String current) {
  if (next == null) return current;
  return next.trim().isEmpty ? current : next;
}
