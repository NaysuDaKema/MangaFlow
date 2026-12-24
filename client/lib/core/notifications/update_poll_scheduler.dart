import 'dart:async';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/notifications/update_notifier.dart';
import 'package:mangaflow/core/storage/settings_store.dart';
import 'package:mangaflow/data/repositories/updates_repository.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:workmanager/workmanager.dart';

/// Unique WorkManager task name (must stay stable: WorkManager identifies the
/// periodic job by it).
const String updatePollTaskName = 'mangaflow.updates.poll';

/// User-selectable poll periods. 15 minutes is WorkManager's hard minimum
/// (D-12 documents the resulting delivery delay as an accepted trade-off).
const List<int> updatePollIntervalMinutesOptions = <int>[15, 30, 60, 180, 360];

/// Default period, aligned with `MANGAFLOW_UPDATE_INTERVAL_MINUTES` (30).
const int defaultUpdatePollIntervalMinutes = 30;

/// `SharedPreferences` key holding the chosen poll period in minutes.
const String updatePollIntervalPrefsKey = 'mangaflow.updates.pollIntervalMinutes';

/// `true` when the periodic poll can run on this platform.
bool supportsUpdatePolling() {
  try {
    return Platform.isAndroid || Platform.isIOS;
  } catch (_) {
    return false;
  }
}

/// Top-level WorkManager entry point. `vm:entry-point` is required so the
/// tree-shaker keeps it in release builds.
@pragma('vm:entry-point')
void updatePollDispatcher() {
  Workmanager().executeTask((String task, Map<String, dynamic>? inputData) async {
    if (task != updatePollTaskName) return true;
    try {
      WidgetsFlutterBinding.ensureInitialized();
      await runUpdatePollOnce();
    } catch (error, stackTrace) {
      // Never report failure to WorkManager: a `false` return makes it retry
      // with backoff, which for a best-effort feed poll only wastes battery.
      debugPrint('MangaFlow: фоновый опрос /updates не удался ($error)');
      debugPrintStack(stackTrace: stackTrace);
    }
    return true;
  });
}

/// One poll: read the settings from persistent storage, ask `/updates` and post a
/// local notification for anything new. Runs in the WorkManager isolate, so it
/// builds its own [ApiClient] instead of reading Riverpod providers.
Future<int> runUpdatePollOnce({UpdateNotifier? notifier}) async {
  final store = await SettingsStore.create();
  final settings = store.settings;
  if (settings.baseUrl.trim().isEmpty) return 0;

  final api = ApiClient(baseUrl: settings.baseUrl)..setToken(settings.token);
  try {
    final repository = UpdatesRepository(api);
    final feed = await repository.feed(onlySubscriptions: true, pageSize: 50);
    final fresh = feed.entries.where((entry) => entry.isNew).toList();
    if (fresh.isEmpty) return 0;

    final target = notifier ?? createUpdateNotifier();
    await target.initialize();
    await target.notifyUpdates(fresh);

    // Mark them delivered so the next poll does not repeat the same chapters.
    try {
      await repository.ack(fresh.map((entry) => entry.id).toList());
    } catch (_) {
      // A failed ack only means the next poll repeats the notification.
    }
    return fresh.length;
  } catch (error) {
    debugPrint('MangaFlow: опрос /updates завершился ошибкой ($error)');
    return 0;
  } finally {
    api.close();
  }
}

/// Registers/cancels the periodic `/updates` poll on Android/iOS.
class UpdatePollScheduler {
  UpdatePollScheduler({Workmanager? workmanager})
      : _workmanager = workmanager ?? Workmanager();

  final Workmanager _workmanager;
  bool _initialized = false;

  Future<void> _ensureInitialized() async {
    if (_initialized || !supportsUpdatePolling()) return;
    await _workmanager.initialize(updatePollDispatcher);
    _initialized = true;
  }

  /// Persisted period, defaulting to [defaultUpdatePollIntervalMinutes].
  Future<int> intervalMinutes() async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final stored = prefs.getInt(updatePollIntervalPrefsKey);
      if (stored != null && updatePollIntervalMinutesOptions.contains(stored)) {
        return stored;
      }
    } catch (_) {
      // Persistent storage unavailable: fall back to the default.
    }
    return defaultUpdatePollIntervalMinutes;
  }

  /// Re-arms the WorkManager callback dispatcher after a cold start.
  ///
  /// The OS keeps the periodic job itself across restarts, but the Dart-side
  /// handle that lets the background isolate reach [updatePollDispatcher] is
  /// (re)written by `initialize`. Calling this is idempotent and cheap.
  Future<void> restoreIfEnabled() async {
    if (!await isEnabled()) return;
    await _ensureInitialized();
  }

  /// `true` when the periodic task is currently registered.
  Future<bool> isEnabled() async {
    if (!supportsUpdatePolling()) return false;
    try {
      final prefs = await SharedPreferences.getInstance();
      return prefs.getBool(_enabledKey) ?? false;
    } catch (_) {
      return false;
    }
  }

  /// Registers the periodic task with the OS.
  ///
  /// [intervalMinutes] is clamped to the platform minimum of 15 minutes; values
  /// below it are silently raised instead of failing registration.
  Future<void> enable({int? intervalMinutes}) async {
    if (!supportsUpdatePolling()) return;
    final minutes = (intervalMinutes ?? await this.intervalMinutes()).clamp(15, 24 * 60);
    await _ensureInitialized();
    await _workmanager.registerPeriodicTask(
      updatePollTaskName,
      updatePollTaskName,
      frequency: Duration(minutes: minutes),
      initialDelay: const Duration(minutes: 1),
      constraints: Constraints(networkType: NetworkType.connected),
      existingWorkPolicy: ExistingWorkPolicy.replace,
    );
    await _writePrefs(minutes, enabled: true);
  }

  /// Cancels the periodic task.
  Future<void> disable() async {
    if (!supportsUpdatePolling()) return;
    try {
      await _ensureInitialized();
      await _workmanager.cancelByUniqueName(updatePollTaskName);
    } catch (_) {
      // Cancelling a task that was never registered is not an error.
    }
    await _writePrefs(await intervalMinutes(), enabled: false);
  }

  Future<void> _writePrefs(int minutes, {required bool enabled}) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setInt(updatePollIntervalPrefsKey, minutes);
      await prefs.setBool(_enabledKey, enabled);
    } catch (_) {
      // In-memory only: the OS-side registration still happened.
    }
  }

  static const String _enabledKey = 'mangaflow.updates.pollEnabled';
}
