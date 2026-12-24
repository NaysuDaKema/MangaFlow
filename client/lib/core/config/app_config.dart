import 'dart:io' show Platform;

/// Static, compile-time configuration for the client.
class AppConfig {
  const AppConfig();

  static const String appName = 'MangaFlow';
  static const String appVersion = '1.0.0';
  static const String applicationId = 'app.mangaflow.reader';
  static const String license = 'MIT';

  /// `--dart-define=MANGAFLOW_API_BASE_URL=http://host:8000` (wins over everything).
  static const String envBaseUrl = String.fromEnvironment('MANGAFLOW_API_BASE_URL');

  /// True when [envBaseUrl] was supplied at build time.
  static bool get hasEnvBaseUrl => envBaseUrl.isNotEmpty;

  /// Android emulator -> `http://10.0.2.2:8000`, everything else -> `http://127.0.0.1:8000`.
  /// An explicit [envBaseUrl] always wins.
  static String get defaultBaseUrl {
    if (envBaseUrl.isNotEmpty) return envBaseUrl;
    if (Platform.isAndroid) return 'http://10.0.2.2:8000';
    return 'http://127.0.0.1:8000';
  }

  /// Windows | Linux | macOS.
  static bool get isDesktop => Platform.isWindows || Platform.isLinux || Platform.isMacOS;

  /// Android | iOS.
  static bool get isMobile => Platform.isAndroid || Platform.isIOS;

  /// `dart:io`'s `Platform.isAndroid` cannot be evaluated in a `const` context, so this
  /// compile-time flag is fed by `--dart-define=MANGAFLOW_IS_ANDROID=true`. Prefer the
  /// runtime check (`Platform.isAndroid` / `isMobile`) for branching.
  static const bool isAndroid = bool.fromEnvironment('MANGAFLOW_IS_ANDROID');

  /// `>=` means the desktop layout.
  static const double desktopBreakpoint = 900;
  static const int defaultPageSize = 24;
  static const int historyLimit = 500;

  static final RegExp _schemePattern = RegExp(r'^[a-zA-Z][a-zA-Z0-9+.\-]*://');
  static final RegExp _whitespacePattern = RegExp(r'\s');

  /// Normalises user input: trims, adds `http://` when the scheme is missing, strips a
  /// trailing `/`, and appends nothing else. Returns `null` when it cannot be salvaged
  /// (empty input, embedded whitespace, or a bare scheme with no host).
  static String? normaliseBaseUrl(String raw) {
    final trimmed = raw.trim();
    if (trimmed.isEmpty) return null;
    if (_whitespacePattern.hasMatch(trimmed)) return null;

    final match = _schemePattern.firstMatch(trimmed);
    final prefix = match?.group(0) ?? 'http://';
    var rest = match == null ? trimmed : trimmed.substring(match.end);

    while (rest.endsWith('/')) {
      rest = rest.substring(0, rest.length - 1);
    }
    if (rest.isEmpty) return null;

    return '$prefix$rest';
  }
}
