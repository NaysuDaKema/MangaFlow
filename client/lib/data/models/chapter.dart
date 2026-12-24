import 'title_card.dart' show parseApiDate;

/// `Chapter` — `docs/API.md` §4. Also used for bookmarks
/// (`GET /library/bookmarks`) and inside `TitleDetail.chapters`.
class Chapter {
  const Chapter({
    this.id = '',
    this.titleId = '',
    this.sourceId = '',
    this.language = '',
    this.number,
    this.volume,
    this.pagesCount,
    this.title,
    this.uploader,
    this.publishedAtRaw,
    this.publishedAt,
    this.isBookmarked = false,
    this.isDownloaded = false,
    this.read = false,
    this.progress = 0.0,
  });

  /// Namespaced global id, e.g. `mangadex:chapter-uuid`.
  final String id;
  final String titleId;
  final String sourceId;
  final String language;
  final double? number;
  final int? volume;
  final int? pagesCount;
  final String? title;
  final String? uploader;

  /// `published_at` exactly as received.
  final String? publishedAtRaw;
  final DateTime? publishedAt;
  final bool isBookmarked;
  final bool isDownloaded;
  final bool read;

  /// Reading progress in `0.0 … 1.0`.
  final double progress;

  factory Chapter.fromJson(Map<String, dynamic> json) {
    final rawPublishedAt = json['published_at'];
    return Chapter(
      id: _asString(json['id']),
      titleId: _asString(json['title_id']),
      sourceId: _asString(json['source_id']),
      language: _asString(json['language']),
      number: _asDouble(json['number']),
      volume: _asInt(json['volume']),
      pagesCount: _asInt(json['pages_count']),
      title: _asStringOrNull(json['title']),
      uploader: _asStringOrNull(json['uploader']),
      publishedAtRaw: _asStringOrNull(rawPublishedAt),
      publishedAt: parseApiDate(rawPublishedAt),
      isBookmarked: _asBool(json['is_bookmarked']),
      isDownloaded: _asBool(json['is_downloaded']),
      read: _asBool(json['read']),
      progress: _asDouble(json['progress']) ?? 0.0,
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'title_id': titleId,
        'source_id': sourceId,
        'number': number,
        'volume': volume,
        'title': title,
        'language': language,
        'pages_count': pagesCount,
        'published_at': publishedAtRaw ?? publishedAt?.toIso8601String(),
        'uploader': uploader,
        'is_bookmarked': isBookmarked,
        'is_downloaded': isDownloaded,
        'read': read,
        'progress': progress,
      };

  /// The contract freezes this to the locally mutable fields only.
  Chapter copyWith({
    bool? isBookmarked,
    bool? isDownloaded,
    bool? read,
    double? progress,
  }) =>
      Chapter(
        id: id,
        titleId: titleId,
        sourceId: sourceId,
        language: language,
        number: number,
        volume: volume,
        pagesCount: pagesCount,
        title: title,
        uploader: uploader,
        publishedAtRaw: publishedAtRaw,
        publishedAt: publishedAt,
        isBookmarked: isBookmarked ?? this.isBookmarked,
        isDownloaded: isDownloaded ?? this.isDownloaded,
        read: read ?? this.read,
        progress: progress ?? this.progress,
      );

  /// Human label, e.g. `Глава 12.5 — The meeting`.
  ///
  /// Degrades gracefully: no title -> `Глава 12.5`, no number -> the title, and
  /// neither -> `Глава`.
  String get displayName {
    final rawTitle = title?.trim();
    final hasTitle = rawTitle != null && rawTitle.isNotEmpty;
    final n = number;
    if (n == null) return hasTitle ? rawTitle! : 'Глава';
    final label = 'Глава ${_formatChapterNumber(n)}';
    return hasTitle ? '$label — $rawTitle' : label;
  }
}

/// `12.0 -> "12"`, `12.5 -> "12.5"` (mirrors `Formatters.chapterNumber`).
String _formatChapterNumber(double value) {
  if (value.isNaN || value.isInfinite) return value.toString();
  if (value == value.roundToDouble()) return value.toInt().toString();
  return value.toString();
}

String _asString(Object? value, {String fallback = ''}) =>
    value is String ? value : fallback;

String? _asStringOrNull(Object? value) {
  if (value is! String) return null;
  final trimmed = value.trim();
  return trimmed.isEmpty ? null : trimmed;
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
