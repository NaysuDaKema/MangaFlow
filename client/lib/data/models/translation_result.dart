/// `TranslationResult` — the body of `POST /translate` (`docs/API.md` §5).
class TranslationResult {
  const TranslationResult({
    this.pageHash = '',
    this.engine = '',
    this.sourceLang = '',
    this.targetLang = '',
    this.imageUrl = '',
    this.cached = false,
    this.blocks = 0,
    this.width = 0,
    this.height = 0,
    this.elapsedMs = 0,
  });

  /// Content hash of the source page; the cache key of the translated PNG.
  final String pageHash;
  final String engine;
  final String sourceLang;
  final String targetLang;

  /// `/api/v1/translate/{page_hash}` — relative; resolve against the API base URL.
  final String imageUrl;
  final bool cached;
  final int blocks;
  final int width;
  final int height;
  final int elapsedMs;

  factory TranslationResult.fromJson(Map<String, dynamic> json) =>
      TranslationResult(
        pageHash: _asString(json['page_hash']),
        engine: _asString(json['engine']),
        sourceLang: _asString(json['source_lang']),
        targetLang: _asString(json['target_lang']),
        imageUrl: _asString(json['image_url']),
        cached: _asBool(json['cached']),
        blocks: _asInt(json['blocks']) ?? 0,
        width: _asInt(json['width']) ?? 0,
        height: _asInt(json['height']) ?? 0,
        elapsedMs: _asInt(json['elapsed_ms']) ?? 0,
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'page_hash': pageHash,
        'cached': cached,
        'engine': engine,
        'source_lang': sourceLang,
        'target_lang': targetLang,
        'blocks': blocks,
        'image_url': imageUrl,
        'width': width,
        'height': height,
        'elapsed_ms': elapsedMs,
      };

  TranslationResult copyWith({
    String? pageHash,
    String? engine,
    String? sourceLang,
    String? targetLang,
    String? imageUrl,
    bool? cached,
    int? blocks,
    int? width,
    int? height,
    int? elapsedMs,
  }) =>
      TranslationResult(
        pageHash: pageHash ?? this.pageHash,
        engine: engine ?? this.engine,
        sourceLang: sourceLang ?? this.sourceLang,
        targetLang: targetLang ?? this.targetLang,
        imageUrl: imageUrl ?? this.imageUrl,
        cached: cached ?? this.cached,
        blocks: blocks ?? this.blocks,
        width: width ?? this.width,
        height: height ?? this.height,
        elapsedMs: elapsedMs ?? this.elapsedMs,
      );
}

/// `TranslationCacheStats` — `GET /translate/cache/stats` (`docs/API.md` §5).
class TranslationCacheStats {
  const TranslationCacheStats({
    this.entries = 0,
    this.bytes = 0,
    this.hits = 0,
    this.misses = 0,
    this.hitRate = 0.0,
  });

  final int entries;
  final int bytes;
  final int hits;
  final int misses;

  /// `0.0 … 1.0`.
  final double hitRate;

  factory TranslationCacheStats.fromJson(Map<String, dynamic> json) =>
      TranslationCacheStats(
        entries: _asInt(json['entries']) ?? 0,
        bytes: _asInt(json['bytes']) ?? 0,
        hits: _asInt(json['hits']) ?? 0,
        misses: _asInt(json['misses']) ?? 0,
        hitRate: _asDouble(json['hit_rate']) ?? 0.0,
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'entries': entries,
        'bytes': bytes,
        'hits': hits,
        'misses': misses,
        'hit_rate': hitRate,
      };
}

String _asString(Object? value, {String fallback = ''}) =>
    value is String ? value : fallback;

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
