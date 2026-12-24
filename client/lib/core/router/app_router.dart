import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/features/catalog/catalog_screen.dart';
import 'package:mangaflow/features/home/home_screen.dart';
import 'package:mangaflow/features/library/cbz_screen.dart';
import 'package:mangaflow/features/library/library_screen.dart';
import 'package:mangaflow/features/plugins/plugins_screen.dart';
import 'package:mangaflow/features/reader/reader_screen.dart';
import 'package:mangaflow/features/settings/settings_screen.dart';
import 'package:mangaflow/features/shell/app_shell.dart';
import 'package:mangaflow/features/sources/sources_screen.dart';
import 'package:mangaflow/features/subscriptions/subscriptions_screen.dart';
import 'package:mangaflow/features/sync/sync_screen.dart';
import 'package:mangaflow/features/title/title_screen.dart';
import 'package:mangaflow/features/updates/updates_screen.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Frozen route paths and id-safe builders.
///
/// Ids are global (`mangadex:80145cd2-…`) and may contain `:` and `/`, so they always
/// travel as query parameters (`Uri.encodeComponent` in, decoded query values out).
class AppRoutes {
  const AppRoutes._();

  static const String home = '/home';
  static const String catalog = '/catalog';
  static const String library = '/library';
  static const String sources = '/sources';
  static const String settings = '/settings';

  // ------------------------------------------------------------------ v2 routes

  /// `/updates` — the new-chapter feed (a shell branch, it carries the badge).
  static const String updates = '/updates';

  /// `/subscriptions` — notify mode and chapter filter per title.
  static const String subscriptions = '/subscriptions';

  /// `/sync` — ETag status, devices, conflict resolution, envelope I/O.
  static const String sync = '/sync';

  /// `/plugins` — plugin registry, configuration and audit log.
  static const String plugins = '/plugins';

  /// `/cbz` — offline CBZ export/import (D-13).
  static const String cbz = '/cbz';

  static String title(String titleId) =>
      '/title?titleId=${Uri.encodeComponent(titleId)}';

  /// Reader is a ROOT-level route (full screen, no navigation chrome).
  ///
  /// `titleId` is an optimisation only: [ReaderController] resolves the title from
  /// `chapter.titleId` when it is missing, so a deep link into a chapter works.
  static String reader(String chapterId, {String? titleId}) =>
      '/reader?chapterId=${Uri.encodeComponent(chapterId)}'
      '${titleId == null ? '' : '&titleId=${Uri.encodeComponent(titleId)}'}';
}

final routerProvider = Provider<GoRouter>((ref) {
  return GoRouter(
    initialLocation: AppRoutes.home,
    debugLogDiagnostics: false,
    redirect: (context, state) {
      if (state.uri.path == '/') {
        return AppRoutes.home;
      }
      return null;
    },
    routes: <RouteBase>[
      StatefulShellRoute.indexedStack(
        builder: (context, state, navigationShell) =>
            AppShell(navigationShell: navigationShell),
        branches: <StatefulShellBranch>[
          StatefulShellBranch(
            routes: <RouteBase>[
              GoRoute(
                path: AppRoutes.home,
                name: 'home',
                builder: (context, state) => const HomeScreen(),
              ),
            ],
          ),
          StatefulShellBranch(
            routes: <RouteBase>[
              GoRoute(
                path: AppRoutes.catalog,
                name: 'catalog',
                builder: (context, state) => CatalogScreen(
                  initialQuery: state.uri.queryParameters['q'],
                ),
              ),
            ],
          ),
          StatefulShellBranch(
            routes: <RouteBase>[
              GoRoute(
                path: AppRoutes.library,
                name: 'library',
                builder: (context, state) => LibraryScreen(
                  initialTab: state.uri.queryParameters['tab'],
                ),
              ),
            ],
          ),
          StatefulShellBranch(
            routes: <RouteBase>[
              GoRoute(
                path: AppRoutes.updates,
                name: 'updates',
                builder: (context, state) => const UpdatesScreen(),
              ),
            ],
          ),
          StatefulShellBranch(
            routes: <RouteBase>[
              GoRoute(
                path: AppRoutes.sources,
                name: 'sources',
                builder: (context, state) => const SourcesScreen(),
              ),
            ],
          ),
          StatefulShellBranch(
            routes: <RouteBase>[
              GoRoute(
                path: AppRoutes.settings,
                name: 'settings',
                builder: (context, state) => const SettingsScreen(),
              ),
            ],
          ),
        ],
      ),
      // v2 secondary screens. Root-level so they can be pushed on top of any
      // branch, and each is also reachable from the in-app navigation:
      // Updates -> Subscriptions, Settings -> Sync, Sources -> Plugins,
      // Library -> CBZ.
      GoRoute(
        path: AppRoutes.subscriptions,
        name: 'subscriptions',
        builder: (context, state) => const SubscriptionsScreen(),
      ),
      GoRoute(
        path: AppRoutes.sync,
        name: 'sync',
        builder: (context, state) => const SyncScreen(),
      ),
      GoRoute(
        path: AppRoutes.plugins,
        name: 'plugins',
        builder: (context, state) => const PluginsScreen(),
      ),
      GoRoute(
        path: AppRoutes.cbz,
        name: 'cbz',
        builder: (context, state) => const CbzScreen(),
      ),
      GoRoute(
        path: '/title',
        name: 'title',
        builder: (context, state) =>
            TitleScreen(titleId: state.uri.queryParameters['titleId'] ?? ''),
      ),
      // Root-level: the reader must NOT be nested under /title, otherwise the
      // title page would be built underneath it and `titleId: ''` would leak.
      GoRoute(
        path: '/reader',
        name: 'reader',
        builder: (context, state) => ReaderScreen(
          chapterId: state.uri.queryParameters['chapterId'] ?? '',
          title: null,
        ),
      ),
    ],
    errorBuilder: (context, state) {
      final t = AppLocalizations.of(context);
      return Scaffold(
        backgroundColor: AppColors.bg,
        body: Center(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                const Icon(
                  Icons.error_outline,
                  size: 48,
                  color: AppColors.textMuted,
                ),
                const SizedBox(height: 16),
                Text(
                  t.labelError,
                  style: const TextStyle(
                    color: AppColors.textPrimary,
                    fontSize: 18,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  state.uri.toString(),
                  textAlign: TextAlign.center,
                  style: const TextStyle(color: AppColors.textMuted),
                ),
                const SizedBox(height: 24),
                FilledButton(
                  onPressed: () => context.go(AppRoutes.home),
                  child: Text(t.navHome),
                ),
              ],
            ),
          ),
        ),
      );
    },
  );
});
