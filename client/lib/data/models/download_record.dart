import 'title_card.dart' show parseApiDate;

/// `DownloadRecord` — an offline chapter stored by the client.
///
/// [fromJson]/[toJson] use the **local** shape (it carries [files] and
/// [sizeBytes]); [DownloadRecord.fromApi] reads the server manifest of
/// `GET /library/downloads` (`docs/API.md` §8), which has neither, so both are
/// filled with empty/zero values there.
///
/// The constructor is deliberately not `const`: [cachedAt] defaults to "now",
/// which no `const` expression can express.
class DownloadRecord {
  DownloadRecord({
    this.chapterId = '',
    this.titleId = '',
    this.titleName = '',
    this.chapterNumber,
    this.pagesCount = 0,
    this.files = const <String>[],
    DateTime? cachedAt,
    this.sizeBytes = 0,
  }) : cachedAt = cachedAt ?? DateTime.now().toUtc();

  final String chapterId;
  final String titleId;
  final String titleName;
  final double? chapterNumber;
  final int pagesCount;

  /// Absolute local file paths, ordered by page index.
  final List<String> files;
  final DateTime cachedAt;
  final int sizeBytes;

  /// Local persistence shape (what [toJson] writes).
  factory DownloadRecord.fromJson(Map<String, dynamic> json) => DownloadRecord(
        chapterId: _asString(json['chapter_id']),
        titleId: _asString(json['title_id']),
        titleName: _asString(json['title_name']),
        chapterNumber: _asDouble(json['chapter_number']),
        pagesCount: _asInt(json['pages_count']) ?? 0,
        files: _asStringList(json['files']),
        cachedAt: parseApiDate(json['cached_at']),
        sizeBytes: _asInt(json['size_bytes']) ?? 0,
      );

  /// Shape of one item of `GET /library/downloads`
  /// (`chapter_id`, `title_id`, `title_name`, `chapter_number`, `pages_count`,
  /// `cached_at`) — no `files` and no `size_bytes`, so a record parsed here can
  /// describe the manifest but cannot read the pages offline.
  factory DownloadRecord.fromApi(Map<String, dynamic> json) => DownloadRecord(
        chapterId: _asString(json['chapter_id']),
        titleId: _asString(json['title_id']),
        titleName: _asString(json['title_name']),
        chapterNumber: _asDouble(json['chapter_number']),
        pagesCount: _asInt(json['pages_count']) ?? 0,
        files: const <String>[],
        cachedAt: parseApiDate(json['cached_at']),
        sizeBytes: 0,
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'chapter_id': chapterId,
        'title_id': titleId,
        'title_name': titleName,
        'chapter_number': chapterNumber,
        'pages_count': pagesCount,
        'files': files,
        'cached_at': cachedAt.toIso8601String(),
        'size_bytes': sizeBytes,
      };

  /// Body used by `POST /library/downloads`.
  Map<String, dynamic> toApiJson() => <String, dynamic>{
        'chapter_id': chapterId,
        'title_id': titleId,
        'title_name': titleName,
        'chapter_number': chapterNumber,
        'pages_count': pagesCount,
      };

  DownloadRecord copyWith({
    String? chapterId,
    String? titleId,
    String? titleName,
    double? chapterNumber,
    int? pagesCount,
    List<String>? files,
    DateTime? cachedAt,
    int? sizeBytes,
  }) =>
      DownloadRecord(
        chapterId: chapterId ?? this.chapterId,
        titleId: titleId ?? this.titleId,
        titleName: titleName ?? this.titleName,
        chapterNumber: chapterNumber ?? this.chapterNumber,
        pagesCount: pagesCount ?? this.pagesCount,
        files: files ?? this.files,
        cachedAt: cachedAt ?? this.cachedAt,
        sizeBytes: sizeBytes ?? this.sizeBytes,
      );
}

String _asString(Object? value, {String fallback = ''}) =>
    value is String ? value : fallback;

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
