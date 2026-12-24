import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/app.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/notifications/update_notifier.dart';
import 'package:mangaflow/core/notifications/update_poll_scheduler.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/core/storage/settings_store.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:window_manager/window_manager.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  final settings = await SettingsStore.create();
  final local = await LocalStore.open();

  if (AppConfig.isAndroid) {
    await SystemChrome.setEnabledSystemUIMode(SystemUiMode.edgeToEdge);
    SystemChrome.setSystemUIOverlayStyle(
      const SystemUiOverlayStyle(
        statusBarColor: Colors.transparent,
        statusBarIconBrightness: Brightness.light,
        statusBarBrightness: Brightness.dark,
        systemNavigationBarColor: Colors.transparent,
        systemNavigationBarDividerColor: Colors.transparent,
        systemNavigationBarIconBrightness: Brightness.light,
      ),
    );
  }

  await _initializeNotifications();

  // `AppConfig.isDesktop` mirrors `Platform`; the runtime check keeps
  // window_manager off any platform that has no window manager.
  final hasDesktopPlatform =
      Platform.isWindows || Platform.isLinux || Platform.isMacOS;
  if (AppConfig.isDesktop && hasDesktopPlatform) {
    await windowManager.ensureInitialized();

    const windowOptions = WindowOptions(
      size: Size(1440, 900),
      minimumSize: Size(1024, 700),
      center: true,
      title: AppConfig.appName,
      titleBarStyle: TitleBarStyle.normal,
    );

    await windowManager.waitUntilReadyToShow(windowOptions, () async {
      await windowManager.show();
      await windowManager.focus();
    });
  }

  runApp(
    ProviderScope(
      overrides: [
        settingsStoreProvider.overrideWithValue(settings),
        localStoreProvider.overrideWithValue(local),
      ],
      child: const MangaFlowApp(),
    ),
  );
}

/// Prepares local notifications (D-12: no FCM) and the periodic `/updates` poll.
///
/// Deliberately non-fatal: a platform that refuses the plugin call must not stop
/// the app from starting, because the whole feature is optional.
Future<void> _initializeNotifications() async {
  try {
    final notifier = createUpdateNotifier();
    // `initialize` only wires the channel and the tap handler; the POST_NOTIFICATIONS
    // permission is requested when the user turns background polling on, not on
    // first launch — an unexplained system dialog is not a good first impression.
    await notifier.initialize();

    // Cold start from a notification tap: hand the target to the router, which
    // picks it up once the widget tree exists.
    if (notifier is LocalUpdateNotifier) {
      final target = await notifier.launchTarget();
      if (target != null) NotificationDeepLinks.publish(target);
    }
  } catch (error) {
    debugPrint(
      'MangaFlow: инициализация уведомлений не удалась, приложение продолжит '
      'работу без них ($error)',
    );
  }

  try {
    if (supportsUpdatePolling()) {
      // Re-arms the dispatcher for an already-registered periodic poll. Calling
      // `enable()` is the user's decision, made from the updates screen.
      await UpdatePollScheduler().restoreIfEnabled();
    }
  } catch (error) {
    debugPrint('MangaFlow: WorkManager недоступен ($error)');
  }
}
