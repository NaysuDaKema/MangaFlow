/// Tolerant JSON coercion helpers shared by the v2 models.
///
/// Every v1 model file re-declares its own private `_asString` /
/// `_asInt` / ... helpers (library-private, so there is no conflict). The v2
/// models are numerous enough that duplicating them again would be noise, so
/// they live here as a small static-only class instead of top-level functions —
/// a static class cannot collide with anything a model file exports.
///
/// Contract: a missing or mistyped key never throws, it degrades to the
/// documented fallback. That is what keeps the client usable against an older
/// backend (`docs/CONTRACTS.md` §0).
class Json {
  const Json._();

  /// `''` when the key is absent or not a string.
  static String string(Object? value, {String fallback = ''}) =>
      value is String ? value : fallback;

  /// `null` for absent, non-string or blank values (blank is normalised away).
  static String? stringOrNull(Object? value) {
    if (value is! String) return null;
    final trimmed = value.trim();
    return trimmed.isEmpty ? null : trimmed;
  }

  static int? asInt(Object? value) {
    if (value is int) return value;
    if (value is num) return value.toInt();
    if (value is String) return int.tryParse(value.trim());
    return null;
  }

  static double? asDouble(Object? value) {
    if (value is double) return value;
    if (value is num) return value.toDouble();
    if (value is String) return double.tryParse(value.trim());
    return null;
  }

  static bool bool_(Object? value, {bool fallback = false}) =>
      boolOrNull(value) ?? fallback;

  static bool? boolOrNull(Object? value) {
    if (value is bool) return value;
    if (value is num) return value != 0;
    if (value is String) {
      final raw = value.trim().toLowerCase();
      if (raw.isEmpty) return null;
      if (raw == 'true' || raw == '1' || raw == 'yes') return true;
      if (raw == 'false' || raw == '0' || raw == 'no') return false;
    }
    return null;
  }

  /// Non-empty strings only; blanks are dropped rather than kept as `''`.
  static List<String> stringList(Object? value) {
    if (value is! List) return const <String>[];
    final out = <String>[];
    for (final item in value) {
      if (item is String && item.trim().isNotEmpty) out.add(item);
    }
    return out;
  }

  /// `{...}` for a JSON object, empty map otherwise. Values are cast shallowly.
  static Map<String, dynamic> map(Object? value) {
    if (value is Map<String, dynamic>) return value;
    if (value is Map) {
      return value.map<String, dynamic>(
        (key, item) => MapEntry<String, dynamic>(key.toString(), item),
      );
    }
    return const <String, dynamic>{};
  }

  /// Maps a JSON array of objects through [parse], skipping malformed items.
  static List<T> mapList<T>(
    Object? value,
    T Function(Map<String, dynamic> json) parse,
  ) {
    if (value is Map) {
      // Envelope tolerance: `{"items": [...]}` / `{"data": [...]}`.
      for (final key in const <String>['items', 'data', 'results']) {
        final nested = value[key];
        if (nested is List) return mapList<T>(nested, parse);
      }
      return <T>[];
    }
    if (value is! List) return <T>[];
    final out = <T>[];
    for (final item in value) {
      if (item is Map) {
        out.add(parse(item.map<String, dynamic>(
          (key, entry) => MapEntry<String, dynamic>(key.toString(), entry),
        )));
      }
    }
    return out;
  }

  /// Parses an ISO-8601 timestamp (with or without `Z`); always UTC.
  static DateTime? date(Object? value) {
    if (value is DateTime) return value.toUtc();
    if (value is int) {
      return DateTime.fromMillisecondsSinceEpoch(value, isUtc: true);
    }
    if (value is String) {
      final parsed = DateTime.tryParse(value.trim());
      return parsed?.toUtc();
    }
    return null;
  }

  /// `toIso8601String()` with an explicit `Z`, or null.
  static String? dateToIso(DateTime? value) =>
      value?.toUtc().toIso8601String();
}
