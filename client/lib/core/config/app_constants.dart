/// Frozen enumerations and small value tables shared across the client.
class AppConstants {
  const AppConstants._();

  static const List<String> contentTypes = ['manga', 'manhwa', 'manhua'];
  static const List<String> statuses = ['ongoing', 'completed', 'hiatus', 'dropped', 'unknown'];
  static const List<String> sorts = ['popular', 'latest', 'rating', 'title', 'chapters'];
  static const List<String> originalLanguages = ['ja', 'ko', 'zh', 'en', 'ru', 'other'];
  static const List<int> preloadOptions = [1, 2, 3, 5, 8];
  static const List<int> yearRange = [1950, 2030];
  static const Duration progressDebounce = Duration(seconds: 2);
  static const Duration searchDebounce = Duration(milliseconds: 400);
  static const Duration toastDuration = Duration(seconds: 3);

  /// Plain human labels keyed by ISO-639-1 code.
  static const Map<String, String> _languageLabels = <String, String>{
    'ja': 'Japanese',
    'ko': 'Korean',
    'zh': 'Chinese',
    'en': 'English',
    'ru': 'Russian',
    'other': 'Other',
  };

  /// Human label for an original-language code, falling back to the uppercased code.
  static String languageDisplayName(String code) {
    final key = code.trim().toLowerCase();
    if (key.isEmpty) return '';
    return _languageLabels[key] ?? key.toUpperCase();
  }
}
