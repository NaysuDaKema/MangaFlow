import 'dart:convert';
import 'dart:math';

import 'package:flutter/foundation.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// Reader colour scheme preference.
enum ThemePreference { dark, light, system }

/// How the reader lays pages out.
enum ReaderModePreference { auto, paged, webtoon }

/// Requested image quality. `wire` is the value sent to the backend,
/// `targetWidth` is the proxy width (null = original, unproxied).
enum ImageQuality { low, medium, high, original }

extension ImageQualityX on ImageQuality {
  /// Backend wire value (`low` | `medium` | `high` | `original`).
  String get wire {
    switch (this) {
      case ImageQuality.low:
        return 'low';
      case ImageQuality.medium:
        return 'medium';
      case ImageQuality.high:
        return 'high';
      case ImageQuality.original:
        return 'original';
    }
  }

  /// Pixel width to request from `/api/v1/image`, `null` for the original file.
  int? get targetWidth {
    switch (this) {
      case ImageQuality.low:
        return 480;
      case ImageQuality.medium:
        return 800;
      case ImageQuality.high:
        return 1280;
      case ImageQuality.original:
        return null;
    }
  }
}

/// Immutable snapshot of every user-tunable setting.
@immutable
class AppSettings {
  const AppSettings({
    this.baseUrl = '',
    this.baseUrlUserSet = false,
    this.locale = 'ru',
    this.theme = ThemePreference.dark,
    this.targetLanguage = 'ru',
    this.autoTranslate = true,
    this.imageQuality = ImageQuality.high,
    this.readerMode = ReaderModePreference.auto,
    this.preloadCount = 3,
    this.showOriginalFirst = true,
    this.nickname,
    this.token,
    this.deviceId,
  });

  /// Backend root, normalised, never ends with `/`.
  final String baseUrl;

  /// `true` once the user typed/confirmed an address in Settings → Server.
  ///
  /// Distinguishes "the user chose this address" from "the store filled in the
  /// default on first launch": only the former may override the build-time
  /// `--dart-define=MANGAFLOW_API_BASE_URL` on later launches.
  final bool baseUrlUserSet;

  /// UI locale: `'ru' | 'en' | 'system'`.
  final String locale;

  final ThemePreference theme;

  /// Translation target language, e.g. `'ru'`.
  final String targetLanguage;

  final bool autoTranslate;
  final ImageQuality imageQuality;
  final ReaderModePreference readerMode;
  final int preloadCount;

  /// Show the raw page before the translated one.
  final bool showOriginalFirst;

  final String? nickname;
  final String? token;
  final String? deviceId;

  static const AppSettings defaults = AppSettings(
    baseUrl: '',
    baseUrlUserSet: false,
    locale: 'ru',
    theme: ThemePreference.dark,
    targetLanguage: 'ru',
    autoTranslate: true,
    imageQuality: ImageQuality.high,
    readerMode: ReaderModePreference.auto,
    preloadCount: 3,
    showOriginalFirst: true,
    nickname: null,
    token: null,
    deviceId: null,
  );

  /// `nickname` and `token` are nullable, so they use explicit clear flags
  /// instead of a sentinel (passing `null` keeps the current value).
  AppSettings copyWith({
    String? baseUrl,
    bool? baseUrlUserSet,
    String? locale,
    ThemePreference? theme,
    String? targetLanguage,
    bool? autoTranslate,
    ImageQuality? imageQuality,
    ReaderModePreference? readerMode,
    int? preloadCount,
    bool? showOriginalFirst,
    String? nickname,
    bool clearNickname = false,
    String? token,
    bool clearToken = false,
    String? deviceId,
  }) {
    return AppSettings(
      baseUrl: baseUrl ?? this.baseUrl,
      baseUrlUserSet: baseUrlUserSet ?? this.baseUrlUserSet,
      locale: locale ?? this.locale,
      theme: theme ?? this.theme,
      targetLanguage: targetLanguage ?? this.targetLanguage,
      autoTranslate: autoTranslate ?? this.autoTranslate,
      imageQuality: imageQuality ?? this.imageQuality,
      readerMode: readerMode ?? this.readerMode,
      preloadCount: preloadCount ?? this.preloadCount,
      showOriginalFirst: showOriginalFirst ?? this.showOriginalFirst,
      nickname: clearNickname ? null : (nickname ?? this.nickname),
      token: clearToken ? null : (token ?? this.token),
      deviceId: deviceId ?? this.deviceId,
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'baseUrl': baseUrl,
        'baseUrlUserSet': baseUrlUserSet,
        'locale': locale,
        'theme': theme.name,
        'targetLanguage': targetLanguage,
        'autoTranslate': autoTranslate,
        'imageQuality': imageQuality.name,
        'readerMode': readerMode.name,
        'preloadCount': preloadCount,
        'showOriginalFirst': showOriginalFirst,
        'nickname': nickname,
        'token': token,
        'deviceId': deviceId,
      };

  /// Tolerant: any missing or mistyped key falls back to the default value.
  factory AppSettings.fromJson(Map<String, dynamic> json) {
    return AppSettings(
      baseUrl: _asString(json['baseUrl']) ?? defaults.baseUrl,
      baseUrlUserSet: _asBool(json['baseUrlUserSet']) ?? defaults.baseUrlUserSet,
      locale: _asString(json['locale']) ?? defaults.locale,
      theme: _themeFrom(json['theme']),
      targetLanguage: _asString(json['targetLanguage']) ?? defaults.targetLanguage,
      autoTranslate: _asBool(json['autoTranslate']) ?? defaults.autoTranslate,
      imageQuality: _qualityFrom(json['imageQuality']),
      readerMode: _readerModeFrom(json['readerMode']),
      preloadCount: _asInt(json['preloadCount']) ?? defaults.preloadCount,
      showOriginalFirst: _asBool(json['showOriginalFirst']) ?? defaults.showOriginalFirst,
      nickname: _asString(json['nickname']),
      token: _asString(json['token']),
      deviceId: _asString(json['deviceId']),
    );
  }

  @override
  String toString() => 'AppSettings(baseUrl: $baseUrl, locale: $locale, '
      'theme: ${theme.name}, imageQuality: ${imageQuality.name}, '
      'readerMode: ${readerMode.name}, preloadCount: $preloadCount)';
}

/// Holds [AppSettings], persists them to `SharedPreferences` and notifies
/// listeners so `settingsProvider` can rebuild.
class SettingsStore extends ChangeNotifier {
  SettingsStore._(this._prefs, this._settings);

  /// `SharedPreferences` key holding `jsonEncode(AppSettings.toJson())`.
  static const String prefsKey = 'mangaflow.settings';

  final SharedPreferences? _prefs;
  AppSettings _settings;

  AppSettings get settings => _settings;

  /// `false` когда постоянное хранилище недоступно и настройки живут только
  /// в памяти процесса (см. [create]).
  bool get isPersistent => _prefs != null;

  /// Reads the stored settings, repairs `baseUrl`/`deviceId` when needed and
  /// already persists those repairs. Never throws on corrupt payloads.
  ///
  /// [envBaseUrl] is the build-time `--dart-define=MANGAFLOW_API_BASE_URL`
  /// value; it is a parameter (defaulting to [AppConfig.envBaseUrl]) so the
  /// priority rules below are unit-testable without a custom build.
  static Future<SettingsStore> create({
    String envBaseUrl = AppConfig.envBaseUrl,
  }) async {
    // `SharedPreferences` пишет в каталог поддержки приложения
    // (%APPDATA%\<Company>\<Product> на Windows). В ограниченных окружениях —
    // политики безопасности, песочница, перенаправленный или доступный только
    // для чтения профиль — этот каталог может быть недоступен. Приложение
    // обязано запуститься и остаться работоспособным, поэтому деградируем до
    // настроек в памяти, а не выбрасываем исключение из `main()`.
    SharedPreferences? prefs;
    try {
      prefs = await SharedPreferences.getInstance();
    } catch (error, stackTrace) {
      debugPrint(
        'MangaFlow: постоянное хранилище настроек недоступно, '
        'изменения не будут сохраняться между запусками ($error)',
      );
      debugPrintStack(stackTrace: stackTrace);
    }

    AppSettings next = AppSettings.defaults;
    final raw = prefs?.getString(prefsKey);
    if (raw != null && raw.trim().isNotEmpty) {
      try {
        final decoded = jsonDecode(raw);
        if (decoded is Map<String, dynamic>) {
          next = AppSettings.fromJson(decoded);
        } else if (decoded is Map) {
          next = AppSettings.fromJson(_stringKeyed(decoded));
        }
      } catch (_) {
        next = AppSettings.defaults;
      }
    }

    var dirty = false;

    // A build-time address (`--dart-define=MANGAFLOW_API_BASE_URL=…`, how CI
    // builds the client) wins over the default an earlier launch persisted, but
    // never over an address the user typed in Settings → Server.
    //
    // Migration note: installs written before [AppSettings.baseUrlUserSet]
    // existed carry no flag, so a `baseUrl` they stored is treated as an
    // auto-filled default and the build-time address wins once. That is the
    // documented priority ("a field in Settings overrides it" — a field the user
    // types is marked from now on); it also repairs devices stuck on the old
    // `127.0.0.1` development default.
    if (envBaseUrl.isNotEmpty && !next.baseUrlUserSet) {
      final fromEnv = AppConfig.normaliseBaseUrl(envBaseUrl) ?? envBaseUrl;
      if (next.baseUrl != fromEnv) {
        next = next.copyWith(baseUrl: fromEnv);
        dirty = true;
      }
    } else if (next.baseUrl.trim().isEmpty) {
      next = next.copyWith(baseUrl: AppConfig.defaultBaseUrl);
      dirty = true;
    }

    final deviceId = next.deviceId;
    if (deviceId == null || deviceId.trim().isEmpty) {
      next = next.copyWith(deviceId: generateUuidV4());
      dirty = true;
    }

    final store = SettingsStore._(prefs, next);
    if (dirty) {
      await store._persist();
    }
    return store;
  }

  /// Persists [next], replaces the in-memory snapshot and notifies listeners.
  Future<void> save(AppSettings next) async {
    _settings = next;
    await _persist();
    notifyListeners();
  }

  /// `save(settings.copyWith(...))` — same sentinel flags as [AppSettings.copyWith].
  Future<void> patch({
    String? baseUrl,
    bool? baseUrlUserSet,
    String? locale,
    ThemePreference? theme,
    String? targetLanguage,
    bool? autoTranslate,
    ImageQuality? imageQuality,
    ReaderModePreference? readerMode,
    int? preloadCount,
    bool? showOriginalFirst,
    String? nickname,
    bool clearNickname = false,
    String? token,
    bool clearToken = false,
    String? deviceId,
  }) {
    return save(_settings.copyWith(
      baseUrl: baseUrl,
      baseUrlUserSet: baseUrlUserSet,
      locale: locale,
      theme: theme,
      targetLanguage: targetLanguage,
      autoTranslate: autoTranslate,
      imageQuality: imageQuality,
      readerMode: readerMode,
      preloadCount: preloadCount,
      showOriginalFirst: showOriginalFirst,
      nickname: nickname,
      clearNickname: clearNickname,
      token: token,
      clearToken: clearToken,
      deviceId: deviceId,
    ));
  }

  Future<void> _persist() async {
    final prefs = _prefs;
    if (prefs == null) {
      // Настройки живут только в памяти: постоянное хранилище недоступно.
      return;
    }
    await prefs.setString(prefsKey, jsonEncode(_settings.toJson()));
  }
}

/// RFC 4122 version 4 UUID built from [Random.secure] (no `uuid` dependency).
String generateUuidV4() {
  final random = Random.secure();
  final bytes = List<int>.generate(16, (_) => random.nextInt(256));
  bytes[6] = (bytes[6] & 0x0f) | 0x40; // version 4
  bytes[8] = (bytes[8] & 0x3f) | 0x80; // variant 1
  final hex = bytes.map((b) => b.toRadixString(16).padLeft(2, '0')).join();
  return '${hex.substring(0, 8)}-${hex.substring(8, 12)}-'
      '${hex.substring(12, 16)}-${hex.substring(16, 20)}-${hex.substring(20)}';
}

Map<String, dynamic> _stringKeyed(Map<dynamic, dynamic> source) {
  return source.map<String, dynamic>(
    (key, value) => MapEntry<String, dynamic>(key.toString(), value),
  );
}

String? _asString(Object? value) {
  if (value is String) {
    final trimmed = value.trim();
    return trimmed.isEmpty ? null : value;
  }
  return null;
}

bool? _asBool(Object? value) {
  if (value is bool) return value;
  if (value is num) return value != 0;
  if (value is String) {
    final lower = value.toLowerCase();
    if (lower == 'true' || lower == '1') return true;
    if (lower == 'false' || lower == '0') return false;
  }
  return null;
}

int? _asInt(Object? value) {
  if (value is int) return value;
  if (value is num) return value.toInt();
  if (value is String) return int.tryParse(value.trim());
  return null;
}

ThemePreference _themeFrom(Object? value) {
  if (value is ThemePreference) return value;
  final raw = value is String ? value.trim().toLowerCase() : '';
  for (final option in ThemePreference.values) {
    if (option.name == raw) return option;
  }
  return AppSettings.defaults.theme;
}

ReaderModePreference _readerModeFrom(Object? value) {
  if (value is ReaderModePreference) return value;
  final raw = value is String ? value.trim().toLowerCase() : '';
  for (final option in ReaderModePreference.values) {
    if (option.name == raw) return option;
  }
  return AppSettings.defaults.readerMode;
}

ImageQuality _qualityFrom(Object? value) {
  if (value is ImageQuality) return value;
  final raw = value is String ? value.trim().toLowerCase() : '';
  for (final option in ImageQuality.values) {
    if (option.name == raw) return option;
  }
  return AppSettings.defaults.imageQuality;
}
