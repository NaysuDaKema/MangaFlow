import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:mangaflow/data/models/models.dart';

/// Where a notification tap should take the user.
@immutable
class NotificationTarget {
  const NotificationTarget({this.chapterId, this.titleId});

  final String? chapterId;
  final String? titleId;

  bool get isEmpty =>
      (chapterId == null || chapterId!.isEmpty) &&
      (titleId == null || titleId!.isEmpty);

  /// Payload encoding: `chapterId|titleId`, either side empty when unknown.
  String encode() => '${chapterId ?? ''}|${titleId ?? ''}';

  static NotificationTarget? decode(String? payload) {
    if (payload == null || payload.isEmpty) return null;
    final parts = payload.split('|');
    final chapterId = parts.isNotEmpty ? parts[0].trim() : '';
    final titleId = parts.length > 1 ? parts[1].trim() : '';
    final target = NotificationTarget(
      chapterId: chapterId.isEmpty ? null : chapterId,
      titleId: titleId.isEmpty ? null : titleId,
    );
    return target.isEmpty ? null : target;
  }

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is NotificationTarget &&
          other.chapterId == chapterId &&
          other.titleId == titleId;

  @override
  int get hashCode => Object.hash(chapterId, titleId);

  @override
  String toString() => 'NotificationTarget($chapterId, $titleId)';
}

/// Cross-isolate hand-off for "a notification was tapped".
///
/// A WorkManager callback runs in its own isolate and cannot touch the widget
/// tree, so the tap is published here and the shell listens for it.
class NotificationDeepLinks {
  const NotificationDeepLinks._();

  static final ValueNotifier<NotificationTarget?> pending =
      ValueNotifier<NotificationTarget?>(null);

  static void publish(NotificationTarget? target) {
    if (target == null || target.isEmpty) return;
    pending.value = target;
  }

  static void clear() => pending.value = null;
}

/// What the app can do with the "new chapters" signal on this platform.
abstract class UpdateNotifier {
  /// Android/iOS: a real OS notification channel.
  bool get supportsSystemNotifications;

  /// Prepares the platform plumbing. Safe to call on every platform; a no-op
  /// where there is none.
  Future<void> initialize();

  /// Asks the OS for the notification permission (Android 13+).
  /// Returns `true` when notifications may be posted.
  Future<bool> requestPermission();

  /// Current permission state without prompting.
  Future<bool> hasPermission();

  /// Posts one summary notification for [entries].
  Future<void> notifyUpdates(List<UpdateEntry> entries);

  /// Updates the in-app/OS badge counter.
  Future<void> setBadge(int count);

  Future<void> cancelAll();
}

/// Factory: the single place that decides whether a platform gets system
/// notifications (Android/iOS, D-12) or only an in-app badge (desktop).
UpdateNotifier createUpdateNotifier() {
  try {
    if (Platform.isAndroid || Platform.isIOS) return LocalUpdateNotifier();
  } catch (_) {
    // A platform without `dart:io` (web) silently degrades to the badge.
  }
  return const BadgeUpdateNotifier();
}

/// `flutter_local_notifications` implementation (D-12: **no Firebase/FCM**).
class LocalUpdateNotifier implements UpdateNotifier {
  LocalUpdateNotifier({FlutterLocalNotificationsPlugin? plugin})
      : _plugin = plugin ?? FlutterLocalNotificationsPlugin();

  /// Channel shown in Android's notification settings.
  static const String channelId = 'mangaflow_updates';
  static const String channelName = 'MangaFlow: обновления';
  static const String channelDescription =
      'Новые главы подписок. Опрос выполняется локально (WorkManager), без FCM.';

  /// Stable id so repeated polls replace the previous summary instead of
  /// stacking one notification per run.
  static const int summaryNotificationId = 1001;

  final FlutterLocalNotificationsPlugin _plugin;
  bool _initialized = false;

  @override
  bool get supportsSystemNotifications => true;

  @override
  Future<void> initialize() async {
    if (_initialized) return;
    const settings = InitializationSettings(
      android: AndroidInitializationSettings('@mipmap/ic_launcher'),
      iOS: DarwinInitializationSettings(
        requestAlertPermission: false,
        requestBadgePermission: false,
        requestSoundPermission: false,
      ),
    );
    await _plugin.initialize(
      settings,
      onDidReceiveNotificationResponse: _onResponse,
      onDidReceiveBackgroundNotificationResponse: notificationTapBackground,
    );
    _initialized = true;
  }

  /// Cold start: did the app get launched by tapping a notification?
  Future<NotificationTarget?> launchTarget() async {
    try {
      await initialize();
      final details = await _plugin.getNotificationAppLaunchDetails();
      if (details?.didNotificationLaunchApp != true) return null;
      return NotificationTarget.decode(details?.notificationResponse?.payload);
    } catch (_) {
      return null;
    }
  }

  @override
  Future<bool> requestPermission() async {
    await initialize();
    try {
      final android = _plugin.resolvePlatformSpecificImplementation<
          AndroidFlutterLocalNotificationsPlugin>();
      if (android != null) {
        // API < 33 has no runtime permission; the call answers true there.
        final granted = await android.requestNotificationsPermission();
        return granted ?? true;
      }
      final ios = _plugin.resolvePlatformSpecificImplementation<
          IOSFlutterLocalNotificationsPlugin>();
      if (ios != null) {
        final granted = await ios.requestPermissions(alert: true, badge: true, sound: true);
        return granted ?? false;
      }
    } catch (error) {
      debugPrint('MangaFlow: запрос разрешения на уведомления не удался ($error)');
    }
    return false;
  }

  @override
  Future<bool> hasPermission() async {
    await initialize();
    try {
      final android = _plugin.resolvePlatformSpecificImplementation<
          AndroidFlutterLocalNotificationsPlugin>();
      if (android != null) {
        final enabled = await android.areNotificationsEnabled();
        return enabled ?? true;
      }
    } catch (_) {
      // Fall through to the optimistic answer below.
    }
    return true;
  }

  @override
  Future<void> notifyUpdates(List<UpdateEntry> entries) async {
    if (entries.isEmpty) return;
    await initialize();

    final first = entries.first;
    final title = entries.length == 1
        ? first.titleName
        : '${first.titleName} и ещё ${entries.length - 1}';
    final body = entries.length == 1
        ? first.displayName
        : entries.take(3).map((entry) => entry.displayName).join(' · ');

    final details = NotificationDetails(
      android: AndroidNotificationDetails(
        channelId,
        channelName,
        channelDescription: channelDescription,
        importance: Importance.defaultImportance,
        priority: Priority.defaultPriority,
        styleInformation: BigTextStyleInformation(body),
        groupKey: channelId,
      ),
      iOS: const DarwinNotificationDetails(),
    );

    try {
      await _plugin.show(
        summaryNotificationId,
        title.isEmpty ? 'Новые главы' : title,
        body,
        details,
        payload: NotificationTarget(
          chapterId: first.chapterId,
          titleId: first.titleId,
        ).encode(),
      );
    } catch (error) {
      debugPrint('MangaFlow: не удалось показать уведомление ($error)');
    }
  }

  @override
  Future<void> setBadge(int count) async {
    await initialize();
    try {
      final android = _plugin.resolvePlatformSpecificImplementation<
          AndroidFlutterLocalNotificationsPlugin>();
      // Android has no numeric launcher badge through this plugin; the summary
      // notification is the badge, so a zero count cancels it.
      if (count <= 0 && android != null) {
        await _plugin.cancel(summaryNotificationId);
      }
    } catch (_) {
      // Badge updates are cosmetic — never surface a failure.
    }
  }

  @override
  Future<void> cancelAll() async {
    await initialize();
    try {
      await _plugin.cancelAll();
    } catch (_) {
      // Ignored: nothing to cancel.
    }
  }
}

/// Desktop / unsupported platforms: the badge lives in the app shell (D-12).
class BadgeUpdateNotifier implements UpdateNotifier {
  const BadgeUpdateNotifier();

  @override
  bool get supportsSystemNotifications => false;

  @override
  Future<void> initialize() async {}

  @override
  Future<bool> requestPermission() async => false;

  @override
  Future<bool> hasPermission() async => false;

  @override
  Future<void> notifyUpdates(List<UpdateEntry> entries) async {}

  @override
  Future<void> setBadge(int count) async {}

  @override
  Future<void> cancelAll() async {}
}

void _onResponse(NotificationResponse response) {
  NotificationDeepLinks.publish(NotificationTarget.decode(response.payload));
}

/// Entry point used by the OS when a notification is tapped while the app is
/// backgrounded/killed. Must be top-level with `vm:entry-point`.
@pragma('vm:entry-point')
void notificationTapBackground(NotificationResponse response) {
  NotificationDeepLinks.publish(NotificationTarget.decode(response.payload));
}
