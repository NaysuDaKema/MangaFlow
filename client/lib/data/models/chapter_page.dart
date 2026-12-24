/// `Page` — a single reader page (`docs/API.md` §4, `GET /pages`,
/// `ChapterDetail.pages`).
class ChapterPage {
  const ChapterPage({
    this.index = 0,
    this.url = '',
    this.proxyUrl,
    this.translationUrl,
    this.pageHash,
    this.width,
    this.height,
    this.translated = false,
  });

  /// 0-based page index, as returned by the API.
  final int index;

  /// Upstream image URL.
  final String url;

  /// Relative `/api/v1/image?…` path; preferred for loading.
  final String? proxyUrl;

  /// `/api/v1/translate/{page_hash}` once a translation exists.
  final String? translationUrl;
  final String? pageHash;
  final int? width;
  final int? height;
  final bool translated;

  factory ChapterPage.fromJson(Map<String, dynamic> json) => ChapterPage(
        index: _asInt(json['index']) ?? 0,
        url: _asString(json['url']),
        proxyUrl: _asStringOrNull(json['proxy_url']),
        translationUrl: _asStringOrNull(json['translation_url']),
        pageHash: _asStringOrNull(json['page_hash']),
        width: _asInt(json['width']),
        height: _asInt(json['height']),
        translated: _asBool(json['translated']),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'index': index,
        'url': url,
        'proxy_url': proxyUrl,
        'width': width,
        'height': height,
        'translated': translated,
        'translation_url': translationUrl,
        'page_hash': pageHash,
      };

  /// The contract freezes this to the translation fields only.
  ChapterPage copyWith({
    String? translationUrl,
    String? pageHash,
    bool? translated,
  }) =>
      ChapterPage(
        index: index,
        url: url,
        proxyUrl: proxyUrl,
        translationUrl: translationUrl ?? this.translationUrl,
        pageHash: pageHash ?? this.pageHash,
        width: width,
        height: height,
        translated: translated ?? this.translated,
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

bool _asBool(Object? value) {
  if (value is bool) return value;
  if (value is num) return value != 0;
  if (value is String) {
    final raw = value.trim().toLowerCase();
    return raw == 'true' || raw == '1';
  }
  return false;
}
