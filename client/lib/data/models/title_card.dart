/// `TitleCard` — the catalogue/tile representation of a title.
///
/// Matches `docs/API.md` §3: the object returned by `GET /catalog`, by
/// `GET /library/favorites` and nested inside `GET /home` (`latest`, `popular`)
/// and `TitleDetail.related`.
///
/// JSON keys are `snake_case`, Dart fields are camelCase. Parsing is defensive:
/// a missing or mistyped optional key never throws.
class TitleCard {
  const TitleCard({
    this.id = '',
    this.sourceId = '',
    this.sourceName = '',
    this.title = '',
    this.type = 'manga',
    this.status = 'unknown',
    this.originalLanguage = 'other',
    this.translationStatus = 'none',
    this.altTitles = const <String>[],
    this.genres = const <String>[],
    this.coverUrl,
    this.coverProxyUrl,
    this.description,
    this.updatedAtRaw,
    this.year,
    this.chaptersCount,
    this.rating,
    this.isFavorite = false,
    this.updatedAt,
  });

  /// Namespaced global id, e.g. `mangadex:80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10`.
  final String id;
  final String sourceId;
  final String sourceName;
  final String title;

  /// `manga` | `manhwa` | `manhua`.
  final String type;

  /// `ongoing` | `completed` | `hiatus` | `dropped` | `unknown`.
  final String status;
  final String originalLanguage;

  /// `none` | `partial` | `full` — how much of the title is cached translated.
  final String translationStatus;
  final List<String> altTitles;
  final List<String> genres;
  final String? coverUrl;

  /// Relative `/api/v1/image?…` path; preferred over [coverUrl] because the
  /// backend adds the `Referer`/`User-Agent` headers hotlink-protected CDNs want.
  final String? coverProxyUrl;
  final String? description;

  /// `updated_at` exactly as received, so a re-encoded value round-trips.
  final String? updatedAtRaw;
  final int? year;
  final int? chaptersCount;
  final double? rating;
  final bool isFavorite;
  final DateTime? updatedAt;

  factory TitleCard.fromJson(Map<String, dynamic> json) {
    final rawUpdatedAt = json['updated_at'];
    return TitleCard(
      id: _asString(json['id']),
      sourceId: _asString(json['source_id']),
      sourceName: _asString(json['source_name']),
      title: _asString(json['title']),
      type: _asString(json['type'], fallback: 'manga'),
      status: _asString(json['status'], fallback: 'unknown'),
      originalLanguage: _asString(json['original_language'], fallback: 'other'),
      translationStatus: _asString(json['translation_status'], fallback: 'none'),
      altTitles: _asStringList(json['alt_titles']),
      genres: _asStringList(json['genres']),
      coverUrl: _asStringOrNull(json['cover_url']),
      coverProxyUrl: _asStringOrNull(json['cover_proxy_url']),
      description: _asStringOrNull(json['description']),
      updatedAtRaw: _asStringOrNull(rawUpdatedAt),
      year: _asInt(json['year']),
      chaptersCount: _asInt(json['chapters_count']),
      rating: _asDouble(json['rating']),
      isFavorite: _asBool(json['is_favorite']),
      updatedAt: parseApiDate(rawUpdatedAt),
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'source_id': sourceId,
        'source_name': sourceName,
        'title': title,
        'alt_titles': altTitles,
        'cover_url': coverUrl,
        'cover_proxy_url': coverProxyUrl,
        'type': type,
        'status': status,
        'year': year,
        'original_language': originalLanguage,
        'rating': rating,
        'genres': genres,
        'chapters_count': chaptersCount,
        'description': description,
        'is_favorite': isFavorite,
        'translation_status': translationStatus,
        'updated_at': updatedAtRaw ?? updatedAt?.toIso8601String(),
      };

  /// The contract freezes this to the two locally mutable fields only.
  TitleCard copyWith({bool? isFavorite, String? translationStatus}) => TitleCard(
        id: id,
        sourceId: sourceId,
        sourceName: sourceName,
        title: title,
        type: type,
        status: status,
        originalLanguage: originalLanguage,
        translationStatus: translationStatus ?? this.translationStatus,
        altTitles: altTitles,
        genres: genres,
        coverUrl: coverUrl,
        coverProxyUrl: coverProxyUrl,
        description: description,
        updatedAtRaw: updatedAtRaw,
        year: year,
        chaptersCount: chaptersCount,
        rating: rating,
        isFavorite: isFavorite ?? this.isFavorite,
        updatedAt: updatedAt,
      );

  /// `manhwa` and `manhua` are vertical-strip formats.
  bool get isWebtoon => type == 'manhwa' || type == 'manhua';

  /// Cover URL to load, resolved against [baseUrl] (which never ends with `/`).
  ///
  /// Prefers [coverProxyUrl] and falls back to [coverUrl]. Returns `null` when
  /// neither is present, or when a relative proxy path cannot be resolved
  /// because [baseUrl] is empty and there is no fallback.
  String? coverFor(String baseUrl) {
    final proxy = coverProxyUrl;
    if (proxy != null && proxy.isNotEmpty) {
      if (_isAbsoluteUrl(proxy)) return proxy;
      final base = baseUrl.trim();
      if (base.isNotEmpty) {
        final trimmed =
            base.endsWith('/') ? base.substring(0, base.length - 1) : base;
        return proxy.startsWith('/') ? '$trimmed$proxy' : '$trimmed/$proxy';
      }
    }
    final direct = coverUrl;
    if (direct != null && direct.isNotEmpty) return direct;
    return null;
  }

  static bool _isAbsoluteUrl(String value) =>
      value.startsWith('http://') || value.startsWith('https://');
}

/// Parses an ISO-8601 timestamp from `docs/API.md`, an epoch number, or an
/// already-decoded [DateTime]. Returns `null` instead of throwing.
///
/// The value is **not** converted to local time: a `Z` timestamp stays UTC so
/// `fromJson`/`toJson` round-trip to an equal instant.
DateTime? parseApiDate(Object? value) {
  if (value is DateTime) return value;
  if (value is String) {
    final raw = value.trim();
    if (raw.isEmpty) return null;
    return DateTime.tryParse(raw);
  }
  if (value is num) {
    final raw = value.toInt();
    if (raw <= 0) return null;
    // Values past ~1973 in ms are treated as milliseconds, smaller ones as
    // seconds — both forms are produced by backends in the wild.
    final ms = raw > 100000000000 ? raw : raw * 1000;
    return DateTime.fromMillisecondsSinceEpoch(ms, isUtc: true);
  }
  return null;
}

String _asString(Object? value, {String fallback = ''}) =>
    value is String ? value : fallback;

String? _asStringOrNull(Object? value) {
  if (value is! String) return null;
  final trimmed = value.trim();
  return trimmed.isEmpty ? null : trimmed;
}

List<String> _asStringList(Object? value) {
  if (value is! List) return const <String>[];
  final out = <String>[];
  for (final item in value) {
    if (item is String && item.isNotEmpty) out.add(item);
  }
  return out;
}

int? _asInt(Object? value) {
  if (value is num) return value.toInt();
  if (value is String) return int.tryParse(value.trim());
  return null;
}

double? _asDouble(Object? value) {
  if (value is num) return value.toDouble();
  if (value is String) return double.tryParse(value.trim());
  return null;
}

bool _asBool(Object? value) {
  if (value is bool) return value;
  if (value is num) return value != 0;
  if (value is String) {
    final raw = value.trim().toLowerCase();
    return raw == 'true' || raw == '1';
  }
  return false;
}
