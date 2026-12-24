/// Re-export barrel: the settings model lives in `core/storage/settings_store.dart`
/// (stream A), but `data/models/models.dart` must expose it as a model type.
export 'package:mangaflow/core/storage/settings_store.dart'
    show AppSettings, ThemePreference, ReaderModePreference, ImageQuality;
