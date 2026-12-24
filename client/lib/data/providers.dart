import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/server_warmup.dart';
import 'package:mangaflow/core/notifications/update_notifier.dart';
import 'package:mangaflow/core/notifications/update_poll_scheduler.dart';
import 'package:mangaflow/core/storage/download_manager.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/core/storage/settings_store.dart';
import 'package:mangaflow/core/utils/image_pipeline.dart';
import 'package:mangaflow/data/repositories/catalog_repository.dart';
import 'package:mangaflow/data/repositories/cbz_repository.dart';
import 'package:mangaflow/data/repositories/home_repository.dart';
import 'package:mangaflow/data/repositories/library_repository.dart';
import 'package:mangaflow/data/repositories/per_series_repository.dart';
import 'package:mangaflow/data/repositories/plugins_repository.dart';
import 'package:mangaflow/data/repositories/sources_repository.dart';
import 'package:mangaflow/data/repositories/subscriptions_repository.dart';
import 'package:mangaflow/data/repositories/sync_repository.dart';
import 'package:mangaflow/data/repositories/translate_repository.dart';
import 'package:mangaflow/data/repositories/updates_repository.dart';

/// Riverpod wiring for the data layer (`CLIENT_INTERFACES.md` §15), no codegen.
///
/// [settingsStoreProvider] and [localStoreProvider] are placeholders: `main()`
/// overrides them inside `ProviderScope` with the instances it opened.

final settingsStoreProvider = Provider<SettingsStore>(
  (ref) => throw UnimplementedError('overridden in ProviderScope'),
);

final localStoreProvider = Provider<LocalStore>(
  (ref) => throw UnimplementedError('overridden in ProviderScope'),
);

final settingsProvider =
    Provider<AppSettings>((ref) => ref.watch(settingsStoreProvider).settings);

final apiClientProvider = Provider<ApiClient>((ref) {
  final s = ref.watch(settingsProvider);
  final client = ApiClient(baseUrl: s.baseUrl)..setToken(s.token);
  ref.onDispose(client.close);
  return client;
});

/// App-wide cold-start state of the backend (Render Free sleeps after 15 minutes
/// and needs up to 30 seconds to answer the first request).
///
/// Created eagerly at start-up: the app's first frame kicks off one `/health`
/// probe so the instance is already waking up before the catalog is opened.
final serverWarmupProvider = ChangeNotifierProvider<ServerWarmup>(
  (ref) => ServerWarmup(api: () => ref.read(apiClientProvider)),
);

final catalogRepositoryProvider = Provider<CatalogRepository>(
  (ref) => CatalogRepository(ref.watch(apiClientProvider)),
);

final sourcesRepositoryProvider = Provider<SourcesRepository>(
  (ref) => SourcesRepository(ref.watch(apiClientProvider)),
);

final homeRepositoryProvider = Provider<HomeRepository>(
  (ref) => HomeRepository(ref.watch(apiClientProvider)),
);

final translateRepositoryProvider = Provider<TranslateRepository>(
  (ref) => TranslateRepository(
    api: ref.watch(apiClientProvider),
    store: ref.watch(localStoreProvider),
  ),
);

final libraryRepositoryProvider = Provider<LibraryRepository>(
  (ref) => LibraryRepository(
    api: ref.watch(apiClientProvider),
    store: ref.watch(localStoreProvider),
  ),
);

final downloadManagerProvider = Provider<DownloadManager>(
  (ref) => DownloadManager(
    api: ref.watch(apiClientProvider),
    store: ref.watch(localStoreProvider),
  ),
);

/// Increments whenever the local library changes, so screens can refresh.
final libraryRevisionProvider = StateProvider<int>((ref) => 0);

// ---------------------------------------------------------------------------
// v2: updates, subscriptions, sync, plugins, per-series settings, CBZ
// ---------------------------------------------------------------------------

final updatesRepositoryProvider = Provider<UpdatesRepository>(
  (ref) => UpdatesRepository(ref.watch(apiClientProvider)),
);

final subscriptionsRepositoryProvider = Provider<SubscriptionsRepository>(
  (ref) => SubscriptionsRepository(ref.watch(apiClientProvider)),
);

final syncRepositoryProvider = Provider<SyncRepository>(
  (ref) => SyncRepository(ref.watch(apiClientProvider)),
);

final pluginsRepositoryProvider = Provider<PluginsRepository>(
  (ref) => PluginsRepository(ref.watch(apiClientProvider)),
);

final perSeriesRepositoryProvider = Provider<PerSeriesRepository>(
  (ref) => PerSeriesRepository(
    api: ref.watch(apiClientProvider),
    store: ref.watch(localStoreProvider),
  ),
);

final cbzRepositoryProvider = Provider<CbzRepository>(
  (ref) => CbzRepository(
    api: ref.watch(apiClientProvider),
    store: ref.watch(localStoreProvider),
    downloads: ref.watch(downloadManagerProvider),
  ),
);

/// Platform-appropriate notifier: a real channel on Android, an in-app badge on
/// Desktop (D-12).
final updateNotifierProvider = Provider<UpdateNotifier>(
  (ref) => createUpdateNotifier(),
);

final updatePollSchedulerProvider = Provider<UpdatePollScheduler>(
  (ref) => UpdatePollScheduler(),
);

/// Unacknowledged update count driving the navigation badge.
final updateBadgeProvider = StateProvider<int>((ref) => 0);

/// Byte-bounded LRU cache of decoded page images (see [PageImageCache]).
final pageImageCacheProvider = Provider<PageImageCache>((ref) {
  final cache = PageImageCache();
  ref.onDispose(cache.clear);
  return cache;
});
