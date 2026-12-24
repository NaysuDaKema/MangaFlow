import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/notifications/update_notifier.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/storage/settings_store.dart';
import 'package:mangaflow/core/theme/app_theme.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Root widget: router, themes, localisation and global keyboard shortcuts.
class MangaFlowApp extends ConsumerStatefulWidget {
  const MangaFlowApp({super.key});

  @override
  ConsumerState<MangaFlowApp> createState() => _MangaFlowAppState();
}

class _MangaFlowAppState extends ConsumerState<MangaFlowApp> {
  @override
  void initState() {
    super.initState();
    // Notification taps are published by a background isolate, so they arrive as
    // a value notification rather than through the router.
    NotificationDeepLinks.pending.addListener(_onNotificationTarget);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _onNotificationTarget();
      unawaited(_refreshUpdateBadge());
      // Cold-start probe of the free-tier backend (Render Free sleeps after
      // 15 minutes and needs up to 30 s for the first answer). It runs after the
      // first frame, so it never delays the UI, and `warmUp()` never throws: a
      // sleeping or unreachable server only changes the warm-up status.
      unawaited(ref.read(serverWarmupProvider).warmUp());
    });
  }

  @override
  void dispose() {
    NotificationDeepLinks.pending.removeListener(_onNotificationTarget);
    super.dispose();
  }

  /// Routes a pending notification target into the reader (or the title page).
  void _onNotificationTarget() {
    final target = NotificationDeepLinks.pending.value;
    if (target == null || target.isEmpty) return;
    NotificationDeepLinks.clear();
    final router = ref.read(routerProvider);
    final chapterId = target.chapterId;
    if (chapterId == null || chapterId.isEmpty) {
      final titleId = target.titleId;
      if (titleId != null && titleId.isNotEmpty) {
        router.go(AppRoutes.title(titleId));
      }
      return;
    }
    router.go(AppRoutes.reader(chapterId, titleId: target.titleId));
  }

  /// Seeds the navigation badge so a cold start shows the right count before the
  /// updates screen is ever opened. Failures are ignored: the badge is cosmetic.
  Future<void> _refreshUpdateBadge() async {
    try {
      final feed = await ref.read(updatesRepositoryProvider).feed(
            onlySubscriptions: true,
            pageSize: 50,
          );
      if (!mounted) return;
      ref.read(updateBadgeProvider.notifier).state = feed.badgeCount;
    } catch (_) {
      // Offline or unauthenticated at start-up — keep the badge at zero.
    }
  }

  @override
  Widget build(BuildContext context) {
    final settings = ref.watch(settingsProvider);

    return MaterialApp.router(
      routerConfig: ref.watch(routerProvider),
      debugShowCheckedModeBanner: false,
      theme: AppTheme.light,
      darkTheme: AppTheme.dark,
      themeMode: _themeMode(settings.theme),
      locale: settings.locale == 'system' ? null : Locale(settings.locale),
      supportedLocales: AppLocalizations.supportedLocales,
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      onGenerateTitle: (context) => AppLocalizations.of(context).appTitle,
      builder: (context, child) {
        final media = MediaQuery.of(context);
        final scale = media.textScaler.scale(1.0).clamp(0.8, 1.4);
        return MediaQuery(
          data: media.copyWith(textScaler: TextScaler.linear(scale)),
          child: CallbackShortcuts(
            bindings: <ShortcutActivator, VoidCallback>{
              const SingleActivator(LogicalKeyboardKey.comma, control: true): () =>
                  context.go(AppRoutes.settings),
              const SingleActivator(LogicalKeyboardKey.keyF, control: true): () =>
                  context.go(AppRoutes.catalog),
            },
            child: Focus(
              autofocus: true,
              child: child ?? const SizedBox.shrink(),
            ),
          ),
        );
      },
    );
  }

  ThemeMode _themeMode(ThemePreference preference) {
    switch (preference) {
      case ThemePreference.dark:
        return ThemeMode.dark;
      case ThemePreference.light:
        return ThemeMode.light;
      case ThemePreference.system:
        return ThemeMode.system;
    }
  }
}
