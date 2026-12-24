import 'title_card.dart' show parseApiDate;

/// `HistoryEntry` — `docs/API.md` §8 (`GET /library/history`) and the
/// `continue_reading` section of `GET /home`.
class HistoryEntry {
  const HistoryEntry({
    this.titleId = '',
    this.chapterId = '',
    this.titleName = '',
    this.coverUrl,
    this.chapterNumber,
    this.page = 0,
    this.pagesCount = 0,
    this.progress = 0.0,
    this.updatedAt,
  });

  final String titleId;
  final String chapterId;
  final String titleName;
  final String? coverUrl;
  final double? chapterNumber;

  /// 1-based current page as stored by the backend (`page: 7`).
  final int page;
  final int pagesCount;

  /// `0.0 … 1.0`.
  final double progress;
  final DateTime? updatedAt;

  factory HistoryEntry.fromJson(Map<String, dynamic> json) => HistoryEntry(
        titleId: _asString(json['title_id']),
        chapterId: _asString(json['chapter_id']),
        titleName: _asString(json['title_name']),
        coverUrl: _asStringOrNull(json['cover_url']),
        chapterNumber: _asDouble(json['chapter_number']),
        page: _asInt(json['page']) ?? 0,
        pagesCount: _asInt(json['pages_count']) ?? 0,
        progress: _asDouble(json['progress']) ?? 0.0,
        updatedAt: parseApiDate(json['updated_at']),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'title_id': titleId,
        'chapter_id': chapterId,
        'title_name': titleName,
        'cover_url': coverUrl,
        'chapter_number': chapterNumber,
        'page': page,
        'pages_count': pagesCount,
        'progress': progress,
        'updated_at': updatedAt?.toIso8601String(),
      };

  HistoryEntry copyWith({
    String? titleId,
    String? chapterId,
    String? titleName,
    String? coverUrl,
    double? chapterNumber,
    int? page,
    int? pagesCount,
    double? progress,
    DateTime? updatedAt,
  }) =>
      HistoryEntry(
        titleId: titleId ?? this.titleId,
        chapterId: chapterId ?? this.chapterId,
        titleName: titleName ?? this.titleName,
        coverUrl: coverUrl ?? this.coverUrl,
        chapterNumber: chapterNumber ?? this.chapterNumber,
        page: page ?? this.page,
        pagesCount: pagesCount ?? this.pagesCount,
        progress: progress ?? this.progress,
        updatedAt: updatedAt ?? this.updatedAt,
      );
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
