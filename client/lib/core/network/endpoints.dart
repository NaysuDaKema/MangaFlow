/// Frozen REST path builders. Paths are relative to [apiPrefix] unless stated otherwise.
class Endpoints {
  const Endpoints._();

  static const String health = '/health';
  static const String sources = '/sources';
  static const String sourcesReload = '/sources/reload';

  static String sourcesConfig(String id) => '$sources/${Uri.encodeComponent(id)}/config';

  static String sourcesEnable(String id) => '$sources/${Uri.encodeComponent(id)}/enable';

  static String sourcesCheck(String id) => '$sources/${Uri.encodeComponent(id)}/check';

  static const String catalog = '/catalog';
  static const String genres = '/genres';

  // Пути ОБЯЗАНЫ совпадать с docs/CONTRACTS.md §1.6 и с маршрутами FastAPI:
  // `/titles/…` и `/chapters/…` — во МНОЖЕСТВЕННОМ числе. Ранее здесь было
  // единственное число (`/title/`, `/chapter/`), и любой запрос карточки тайтла
  // или главы получал 404 → в интерфейсе «Запрашиваемые данные не найдены».
  // Регрессию стережёт tests/integration/test_client_endpoints.py.
  static String title(String titleId) => '/titles/${Uri.encodeComponent(titleId)}';

  static String titleChapters(String titleId) => '/titles/${Uri.encodeComponent(titleId)}/chapters';

  static String chapter(String chapterId) => '/chapters/${Uri.encodeComponent(chapterId)}';

  static const String pages = '/pages';

  static const String translate = '/translate';
  static const String translateBatch = '/translate/batch';
  static const String translateCache = '/translate/cache';

  /// `/translate/{page_hash}` — PNG перевода (CONTRACTS §1.6). Путь без
  /// сегмента `image`: именно так объявлен маршрут на бэкенде.
  static String translateImage(String pageHash) => '/translate/${Uri.encodeComponent(pageHash)}';

  static const String home = '/home';
  static const String settings = '/settings';
  static const String authLocal = '/auth/local';
  static const String authMe = '/auth/me';

  static const String favorites = '/library/favorites';

  static String favorite(String titleId) => '$favorites/${Uri.encodeComponent(titleId)}';

  static const String history = '/library/history';

  static String historyItem(String titleId) => '$history/${Uri.encodeComponent(titleId)}';

  static const String progress = '/library/progress';
  static const String bookmarks = '/library/bookmarks';

  static String bookmark(String chapterId) => '$bookmarks/${Uri.encodeComponent(chapterId)}';

  static const String downloads = '/library/downloads';

  static String download(String chapterId) => '$downloads/${Uri.encodeComponent(chapterId)}';

  // ------------------------------------------------------------------ v2 (CONTRACTS §1.6)

  /// `/library/settings/per-series/{title_id}` — reader settings for one title.
  static const String perSeriesSettings = '/library/settings/per-series';

  static String perSeriesSetting(String titleId) =>
      '$perSeriesSettings/${Uri.encodeComponent(titleId)}';

  // ------------------------------------------------- v2: subscriptions & updates

  static const String subscriptions = '/subscriptions';

  static String subscription(String titleId) =>
      '$subscriptions/${Uri.encodeComponent(titleId)}';

  static const String updates = '/updates';
  static const String updatesRefresh = '/updates/refresh';
  static const String updatesAck = '/updates/ack';

  static String updatesJob(String jobId) =>
      '/updates/jobs/${Uri.encodeComponent(jobId)}';

  // ------------------------------------------------------------- v2: sync (D-08)

  static const String syncState = '/sync/state';
  static const String syncPush = '/sync/push';
  static const String syncPull = '/sync/pull';
  static const String syncResolve = '/sync/resolve';
  static const String syncDevices = '/sync/devices';
  static const String syncExport = '/sync/export';
  static const String syncImport = '/sync/import';
  static const String opds = '/opds';

  // ---------------------------------------------------------- v2: plugins (§1.8)

  static const String plugins = '/plugins';
  static const String pluginsInstall = '/plugins/install';
  static const String pluginsReload = '/plugins/reload';

  static String plugin(String pluginId) =>
      '$plugins/${Uri.encodeComponent(pluginId)}';

  static String pluginEnable(String pluginId) => '${plugin(pluginId)}/enable';

  static String pluginDisable(String pluginId) => '${plugin(pluginId)}/disable';

  static String pluginUpdate(String pluginId) => '${plugin(pluginId)}/update';

  static String pluginConfig(String pluginId) => '${plugin(pluginId)}/config';

  static String pluginAudit(String pluginId) => '${plugin(pluginId)}/audit';

  static String pluginCheck(String pluginId) => '${plugin(pluginId)}/check';

  /// Endpoints prefix, WITHOUT a trailing slash. The client appends it to baseUrl.
  static const String apiPrefix = '/api/v1';

  /// `/api/v1/image?url=…&w=…&referer=…` — null/empty optional parameters are omitted.
  static String imageProxy(String url, {int? width, String? referer}) {
    final params = <String>['url=${Uri.encodeComponent(url)}'];
    if (width != null) params.add('w=$width');
    if (referer != null && referer.isNotEmpty) {
      params.add('referer=${Uri.encodeComponent(referer)}');
    }
    return '$apiPrefix/image?${params.join('&')}';
  }
}
