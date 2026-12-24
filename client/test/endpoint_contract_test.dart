import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/endpoints.dart';

/// Контрактный тест «клиент ↔ бэкенд».
///
/// `endpoints_test.dart` проверяет строки, которые сам же и объявляет, поэтому
/// он не способен заметить расхождение с сервером: ровно так в клиенте долго
/// жили `/title/{id}` и `/chapter/{id}` вместо `/titles/{id}` и `/chapters/{id}`,
/// и любая карточка тайтла получала 404.
///
/// Здесь пути сверяются с реальной таблицей маршрутов FastAPI, снятой в
/// `test/fixtures/backend_routes.json`. Актуальность фикстуры стережёт
/// `tests/integration/test_client_endpoints.py` — он сравнивает её с живым
/// приложением, так что обе стороны не могут разойтись незаметно.
void main() {
  const sentinel = '__ID__';

  final fixture = jsonDecode(
    File('test/fixtures/backend_routes.json').readAsStringSync(),
  ) as Map<String, dynamic>;
  final routes = (fixture['paths'] as List).cast<String>().toSet();

  /// Имена параметров на сервере разные (`title_id`, `chapter_id`, …), поэтому
  /// обе стороны приводим к `{}`.
  String normalise(String path) =>
      path.replaceAll(RegExp(r'\{[^}]+\}'), '{}').replaceAll(sentinel, '{}');

  final serverRoutes = routes.map(normalise).toSet();

  /// Как `ApiClient._resolve`: пути без `/api/v1` получают префикс.
  String full(String path) {
    final withoutQuery = path.split('?').first;
    if (withoutQuery == Endpoints.apiPrefix ||
        withoutQuery.startsWith('${Endpoints.apiPrefix}/')) {
      return withoutQuery;
    }
    return '${Endpoints.apiPrefix}$withoutQuery';
  }

  final cases = <String, String>{
    'health': Endpoints.health,
    'sources': Endpoints.sources,
    'sourcesReload': Endpoints.sourcesReload,
    'sourcesConfig': Endpoints.sourcesConfig(sentinel),
    'sourcesEnable': Endpoints.sourcesEnable(sentinel),
    'sourcesCheck': Endpoints.sourcesCheck(sentinel),
    'catalog': Endpoints.catalog,
    'genres': Endpoints.genres,
    'title': Endpoints.title(sentinel),
    'titleChapters': Endpoints.titleChapters(sentinel),
    'chapter': Endpoints.chapter(sentinel),
    'pages': Endpoints.pages,
    'translate': Endpoints.translate,
    'translateBatch': Endpoints.translateBatch,
    'translateCache': Endpoints.translateCache,
    'translateImage': Endpoints.translateImage(sentinel),
    'home': Endpoints.home,
    'settings': Endpoints.settings,
    'authLocal': Endpoints.authLocal,
    'authMe': Endpoints.authMe,
    'favorites': Endpoints.favorites,
    'favorite': Endpoints.favorite(sentinel),
    'history': Endpoints.history,
    'historyItem': Endpoints.historyItem(sentinel),
    'progress': Endpoints.progress,
    'bookmarks': Endpoints.bookmarks,
    'bookmark': Endpoints.bookmark(sentinel),
    'downloads': Endpoints.downloads,
    'download': Endpoints.download(sentinel),
    'perSeriesSettings': Endpoints.perSeriesSettings,
    'perSeriesSetting': Endpoints.perSeriesSetting(sentinel),
    'subscriptions': Endpoints.subscriptions,
    'subscription': Endpoints.subscription(sentinel),
    'updates': Endpoints.updates,
    'updatesRefresh': Endpoints.updatesRefresh,
    'updatesAck': Endpoints.updatesAck,
    'updatesJob': Endpoints.updatesJob(sentinel),
    'syncState': Endpoints.syncState,
    'syncPush': Endpoints.syncPush,
    'syncPull': Endpoints.syncPull,
    'syncResolve': Endpoints.syncResolve,
    'syncDevices': Endpoints.syncDevices,
    'syncExport': Endpoints.syncExport,
    'syncImport': Endpoints.syncImport,
    'opds': Endpoints.opds,
    'plugins': Endpoints.plugins,
    'pluginsInstall': Endpoints.pluginsInstall,
    'pluginsReload': Endpoints.pluginsReload,
    'plugin': Endpoints.plugin(sentinel),
    'pluginEnable': Endpoints.pluginEnable(sentinel),
    'pluginDisable': Endpoints.pluginDisable(sentinel),
    'pluginUpdate': Endpoints.pluginUpdate(sentinel),
    'pluginConfig': Endpoints.pluginConfig(sentinel),
    'pluginAudit': Endpoints.pluginAudit(sentinel),
    'pluginCheck': Endpoints.pluginCheck(sentinel),
    'imageProxy': Endpoints.imageProxy('https://example.org/a.png', width: 100),
  };

  test('фикстура маршрутов бэкенда не пуста', () {
    expect(routes, isNotEmpty);
    expect(routes, contains('/api/v1/health'));
    expect(routes, contains('/api/v1/titles/{title_id}'));
  });

  test('каждый путь клиента существует на бэкенде', () {
    final missing = <String>[];
    cases.forEach((name, raw) {
      final path = normalise(full(raw));
      // Базовые константы (например `/library/settings/per-series`) сами по себе
      // маршрута не имеют, но обязаны быть префиксом настоящего маршрута.
      final ok = serverRoutes.contains(path) ||
          serverRoutes.any((r) => r.startsWith('$path/'));
      if (!ok) missing.add('$name -> ${full(raw)}');
    });
    expect(missing, isEmpty, reason: 'Пути есть в клиенте, но их нет на сервере: $missing');
  });

  test('`absoluteUrl` действительно достраивает префикс `/api/v1`', () {
    final client = ApiClient(baseUrl: 'https://example.org');
    expect(client.absoluteUrl('/titles/x'), 'https://example.org/api/v1/titles/x');
    expect(client.absoluteUrl('/api/v1/image?url=x'), 'https://example.org/api/v1/image?url=x');
    expect(client.absoluteUrl('https://cdn.example.org/a.png'), 'https://cdn.example.org/a.png');
  });
}
