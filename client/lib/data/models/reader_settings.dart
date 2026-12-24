import 'package:mangaflow/core/storage/settings_store.dart'
    show ReaderModePreference;
import 'package:mangaflow/core/utils/json_utils.dart';

/// How a page is fitted into the viewport.
///
/// `contain` preserves the whole page, `cover` fills the viewport (cropping the
/// overflow), `width`/`height` pin one axis, `original` never scales.
enum ReaderFit {
  contain('contain'),
  cover('cover'),
  width('width'),
  height('height'),
  original('original');

  const ReaderFit(this.wire);

  final String wire;

  static ReaderFit? tryFromWire(Object? value) {
    final raw = value is String ? value.trim().toLowerCase() : '';
    for (final fit in ReaderFit.values) {
      if (fit.wire == raw) return fit;
    }
    return null;
  }
}

/// Reader settings **for one title** (`docs/CONTRACTS.md` §1.5,
/// `GET|PUT /library/settings/per-series/{title_id}`).
///
/// Every field is nullable: `null` means "inherit the global setting". That is
/// what makes the fallback in [resolve] explicit rather than a hidden copy of
/// the defaults — a per-series override that the user never set stays unset.
class PerSeriesReaderSettings {
  const PerSeriesReaderSettings({
    this.titleId = '',
    this.mode,
    this.fit,
    this.brightness,
    this.rtl,
    this.preloadCount,
    this.updatedAtRaw,
    this.updatedAt,
  });

  /// Empty object: nothing overridden, everything inherited.
  static const PerSeriesReaderSettings empty = PerSeriesReaderSettings();

  final String titleId;
  final ReaderModePreference? mode;
  final ReaderFit? fit;

  /// Screen brightness multiplier `0.2 … 1.0`; `null` inherits.
  final double? brightness;

  /// Right-to-left page order; `null` inherits the content-type default.
  final bool? rtl;

  final int? preloadCount;
  final String? updatedAtRaw;
  final DateTime? updatedAt;

  bool get isEmpty =>
      mode == null &&
      fit == null &&
      brightness == null &&
      rtl == null &&
      preloadCount == null;

  bool get isNotEmpty => !isEmpty;

  /// Number of overridden fields — drives the "3 своих настройки" badge.
  int get overrideCount => <Object?>[
        mode,
        fit,
        brightness,
        rtl,
        preloadCount,
      ].where((value) => value != null).length;

  /// Merges this override with the global defaults.
  ///
  /// [defaultRtl] is passed in because it depends on the title's content type
  /// (`manhwa`/`manhua` read left-to-right in webtoon mode).
  ResolvedReaderSettings resolve({
    required ReaderModePreference globalMode,
    required ReaderFit globalFit,
    required double globalBrightness,
    required bool globalRtl,
    required int globalPreloadCount,
    bool? defaultRtl,
  }) {
    return ResolvedReaderSettings(
      mode: mode ?? globalMode,
      fit: fit ?? globalFit,
      brightness: (brightness ?? globalBrightness).clamp(0.2, 1.0).toDouble(),
      rtl: rtl ?? defaultRtl ?? globalRtl,
      preloadCount: (preloadCount ?? globalPreloadCount).clamp(1, 8),
    );
  }

  factory PerSeriesReaderSettings.fromJson(Map<String, dynamic> json) {
    final rawUpdated = json['updated_at'];
    return PerSeriesReaderSettings(
      titleId: Json.string(json['title_id']),
      mode: _modeFrom(json['mode'] ?? json['reader_mode']),
      fit: ReaderFit.tryFromWire(json['fit']),
      brightness: Json.asDouble(json['brightness']),
      rtl: Json.boolOrNull(json['rtl']),
      preloadCount: Json.asInt(json['preload_count'] ?? json['preload']),
      updatedAtRaw: Json.stringOrNull(rawUpdated),
      updatedAt: Json.date(rawUpdated),
    );
  }

  /// `null` values are written as `null` on purpose: the API must be able to
  /// distinguish "inherit" from "explicitly set to the default value".
  Map<String, dynamic> toJson() => <String, dynamic>{
        'title_id': titleId,
        'mode': mode?.name,
        'fit': fit?.wire,
        'brightness': brightness,
        'rtl': rtl,
        'preload_count': preloadCount,
        'updated_at': updatedAtRaw ?? Json.dateToIso(updatedAt),
      };

  PerSeriesReaderSettings copyWith({
    String? titleId,
    ReaderModePreference? mode,
    ReaderFit? fit,
    double? brightness,
    bool? rtl,
    int? preloadCount,
    String? updatedAtRaw,
    DateTime? updatedAt,
    bool clearMode = false,
    bool clearFit = false,
    bool clearBrightness = false,
    bool clearRtl = false,
    bool clearPreloadCount = false,
  }) =>
      PerSeriesReaderSettings(
        titleId: titleId ?? this.titleId,
        mode: clearMode ? null : (mode ?? this.mode),
        fit: clearFit ? null : (fit ?? this.fit),
        brightness: clearBrightness ? null : (brightness ?? this.brightness),
        rtl: clearRtl ? null : (rtl ?? this.rtl),
        preloadCount:
            clearPreloadCount ? null : (preloadCount ?? this.preloadCount),
        updatedAtRaw: updatedAtRaw ?? this.updatedAtRaw,
        updatedAt: updatedAt ?? this.updatedAt,
      );

  /// Drops every override, i.e. "back to the global settings".
  PerSeriesReaderSettings cleared() =>
      PerSeriesReaderSettings(titleId: titleId, updatedAt: DateTime.now().toUtc());

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is PerSeriesReaderSettings &&
          other.titleId == titleId &&
          other.mode == mode &&
          other.fit == fit &&
          other.brightness == brightness &&
          other.rtl == rtl &&
          other.preloadCount == preloadCount &&
          other.updatedAtRaw == updatedAtRaw;

  @override
  int get hashCode => Object.hash(
        titleId,
        mode,
        fit,
        brightness,
        rtl,
        preloadCount,
        updatedAtRaw,
      );

  @override
  String toString() =>
      'PerSeriesReaderSettings($titleId, overrides: $overrideCount)';
}

/// Default right-to-left flag for a content type.
///
/// Shared by the reader controller, the CBZ exporter and the reader settings
/// sheet, so `ComicInfo/Manga` (`YesAndRightToLeft`) and the on-screen page
/// order can never disagree (D-13).
bool defaultRtlForContentType(String contentType) {
  final type = contentType.trim().toLowerCase();
  if (type == 'manhwa' || type == 'manhua') return false;
  // Manga — and anything unknown, because manga is the dominant case here.
  return true;
}

/// A [PerSeriesReaderSettings] with every null filled in from the globals.
class ResolvedReaderSettings {
  const ResolvedReaderSettings({
    required this.mode,
    required this.fit,
    required this.brightness,
    required this.rtl,
    required this.preloadCount,
  });

  final ReaderModePreference mode;
  final ReaderFit fit;
  final double brightness;
  final bool rtl;
  final int preloadCount;

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is ResolvedReaderSettings &&
          other.mode == mode &&
          other.fit == fit &&
          other.brightness == brightness &&
          other.rtl == rtl &&
          other.preloadCount == preloadCount;

  @override
  int get hashCode => Object.hash(mode, fit, brightness, rtl, preloadCount);

  @override
  String toString() =>
      'ResolvedReaderSettings(${mode.name}, ${fit.wire}, brightness: '
      '$brightness, rtl: $rtl, preload: $preloadCount)';
}

ReaderModePreference? _modeFrom(Object? value) {
  if (value is ReaderModePreference) return value;
  final raw = value is String ? value.trim().toLowerCase() : '';
  for (final option in ReaderModePreference.values) {
    if (option.name == raw) return option;
  }
  return null;
}
