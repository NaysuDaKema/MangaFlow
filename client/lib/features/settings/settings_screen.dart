import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/config/app_constants.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/server_warmup.dart';
import 'package:mangaflow/core/notifications/update_poll_scheduler.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/core/utils/formatters.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/section_header.dart';

/// Grouped settings: server, reader, translation, appearance, cache, profile
/// and about.
class SettingsScreen extends ConsumerStatefulWidget {
  const SettingsScreen({super.key});

  @override
  ConsumerState<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends ConsumerState<SettingsScreen> {
  static const List<String> _targetLanguages = <String>[
    'ru',
    'en',
    'ja',
    'ko',
    'zh',
  ];

  late final TextEditingController _baseUrlController;
  late final TextEditingController _nicknameController;

  bool _testing = false;
  bool _translatorReachable = false;

  /// Unparseable address typed by the user (`null` while the input is usable).
  String? _inputError;

  /// `true` once the user edited the address field: only then may the stored
  /// value override the build-time `--dart-define` default on the next launch.
  bool _baseUrlEdited = false;

  /// Probe client reused across attempts. Reuse matters: [ApiClient] treats the
  /// *first* fast transport failure as a cold start and the next one as a real
  /// error, so a fresh client per attempt would report «просыпается» forever.
  ApiClient? _probeClient;
  String? _probeClientBaseUrl;

  TranslationCacheStats? _cacheStats;
  int? _imageCacheBytes;
  bool _clearingCache = false;

  /// Periodic `/updates` poll state (D-12), read from the scheduler.
  bool _pollEnabled = false;
  bool _pollBusy = false;
  bool _permissionDenied = false;
  int _pollIntervalMinutes = defaultUpdatePollIntervalMinutes;

  @override
  void initState() {
    super.initState();
    final settings = ref.read(settingsProvider);
    _baseUrlController = TextEditingController(text: settings.baseUrl);
    _nicknameController = TextEditingController(text: settings.nickname ?? '');
    WidgetsBinding.instance.addPostFrameCallback((_) {
      unawaited(_loadCacheStats());
      unawaited(_loadPollState());
    });
  }

  /// Reads the persisted poll configuration so the switch reflects reality rather
  /// than an optimistic local guess.
  Future<void> _loadPollState() async {
    final scheduler = ref.read(updatePollSchedulerProvider);
    final enabled = await scheduler.isEnabled();
    final minutes = await scheduler.intervalMinutes();
    var denied = false;
    if (supportsUpdatePolling()) {
      final notifier = ref.read(updateNotifierProvider);
      denied = enabled && !await notifier.hasPermission();
    }
    if (!mounted) return;
    setState(() {
      _pollEnabled = enabled;
      _pollIntervalMinutes = minutes;
      _permissionDenied = denied;
    });
  }

  Future<void> _setPolling(bool enabled, {int? intervalMinutes}) async {
    setState(() => _pollBusy = true);
    final scheduler = ref.read(updatePollSchedulerProvider);
    final notifier = ref.read(updateNotifierProvider);
    try {
      if (enabled) {
        final granted = await notifier.requestPermission();
        await scheduler.enable(intervalMinutes: intervalMinutes);
        if (!mounted) return;
        setState(() {
          _pollEnabled = true;
          _pollIntervalMinutes =
              intervalMinutes ?? _pollIntervalMinutes;
          _permissionDenied = !granted;
        });
      } else {
        await scheduler.disable();
        if (!mounted) return;
        setState(() {
          _pollEnabled = false;
          _permissionDenied = false;
        });
      }
    } catch (_) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(AppLocalizations.of(context).labelError)),
      );
    } finally {
      if (mounted) setState(() => _pollBusy = false);
    }
  }

  Future<void> _requestPermission() async {
    final granted = await ref.read(updateNotifierProvider).requestPermission();
    if (!mounted) return;
    setState(() => _permissionDenied = !granted);
  }

  @override
  void dispose() {
    _probeClient?.close();
    _baseUrlController.dispose();
    _nicknameController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    // Read `SettingsStore` directly: it is a ChangeNotifier, so a value-level
    // provider would keep returning the cached AppSettings after a write.
    final settings = ref.watch(settingsStoreProvider).settings;
    return Scaffold(
      appBar: AppBar(title: Text(l10n.settingsTitle)),
      body: ListView(
        padding: const EdgeInsets.only(bottom: 32),
        children: <Widget>[
          ..._serverSection(l10n),
          ..._readerSection(l10n, settings),
          ..._translationSection(l10n, settings),
          ..._appearanceSection(l10n, settings),
          ..._notificationsSection(l10n),
          ..._v2Section(l10n),
          ..._cacheSection(l10n),
          ..._profileSection(l10n),
          ..._aboutSection(l10n),
        ],
      ),
    );
  }

  // -------------------------------------------------------------------------
  // notifications (D-12) and the v2 screens
  // -------------------------------------------------------------------------

  List<Widget> _notificationsSection(AppLocalizations l10n) {
    final supported = supportsUpdatePolling();
    return <Widget>[
      SectionHeader(title: l10n.notificationsTitle),
      SwitchListTile(
        secondary: const Icon(
          Icons.notifications_active_outlined,
          color: AppColors.textMuted,
        ),
        value: _pollEnabled,
        title: Text(l10n.notificationsEnable),
        subtitle: Text(
          supported
              ? l10n.notificationsInterval(_pollIntervalMinutes)
              : l10n.notificationsDesktopHint,
          style: const TextStyle(fontSize: 12),
        ),
        onChanged: supported && !_pollBusy
            ? (bool value) => unawaited(_setPolling(value))
            : null,
      ),
      if (supported)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
          child: DropdownButtonFormField<int>(
            value: _pollIntervalMinutes,
            decoration: InputDecoration(
              labelText: l10n.notificationsInterval(_pollIntervalMinutes),
              border: const OutlineInputBorder(),
            ),
            items: <DropdownMenuItem<int>>[
              for (final minutes in updatePollIntervalMinutesOptions)
                DropdownMenuItem<int>(
                  value: minutes,
                  child: Text(l10n.notificationsInterval(minutes)),
                ),
            ],
            onChanged: _pollBusy
                ? null
                : (int? value) {
                    if (value == null) return;
                    unawaited(_setPolling(true, intervalMinutes: value));
                  },
          ),
        ),
      if (_permissionDenied)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 4, 16, 4),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Text(
                l10n.notificationsPermissionDenied,
                style: const TextStyle(color: AppColors.danger, fontSize: 12),
              ),
              const SizedBox(height: 6),
              ConstrainedBox(
                constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
                child: OutlinedButton.icon(
                  onPressed: () => unawaited(_requestPermission()),
                  icon: const Icon(Icons.notifications_outlined, size: 18),
                  label: Text(l10n.notificationsRequestPermission),
                ),
              ),
            ],
          ),
        ),
    ];
  }

  List<Widget> _v2Section(AppLocalizations l10n) {
    return <Widget>[
      SectionHeader(title: l10n.settingsSync),
      _routeTile(
        icon: Icons.sync_outlined,
        title: l10n.settingsSync,
        subtitle: l10n.settingsSyncHint,
        route: AppRoutes.sync,
      ),
      _routeTile(
        icon: Icons.bookmark_outline,
        title: l10n.settingsSubscriptions,
        subtitle: l10n.settingsSubscriptionsHint,
        route: AppRoutes.subscriptions,
      ),
      _routeTile(
        icon: Icons.extension_outlined,
        title: l10n.settingsPlugins,
        subtitle: l10n.settingsPluginsHint,
        route: AppRoutes.plugins,
      ),
      _routeTile(
        icon: Icons.archive_outlined,
        title: l10n.settingsCbz,
        subtitle: l10n.settingsCbzHint,
        route: AppRoutes.cbz,
      ),
    ];
  }

  /// 48 dp minimum touch target for every navigation row (D-15).
  Widget _routeTile({
    required IconData icon,
    required String title,
    required String subtitle,
    required String route,
  }) {
    return ConstrainedBox(
      constraints: const BoxConstraints(minHeight: 48),
      child: ListTile(
        leading: Icon(icon, color: AppColors.textMuted),
        title: Text(title),
        subtitle: Text(subtitle, style: const TextStyle(fontSize: 12)),
        trailing: const Icon(Icons.chevron_right, size: 20),
        onTap: () => context.go(route),
      ),
    );
  }

  // -------------------------------------------------------------------------
  // server
  // -------------------------------------------------------------------------

  List<Widget> _serverSection(AppLocalizations l10n) {
    final warmup = ref.watch(serverWarmupProvider);
    final status = warmup.status;
    return <Widget>[
      SectionHeader(title: l10n.settingsServer),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
        child: TextField(
          controller: _baseUrlController,
          keyboardType: TextInputType.url,
          autocorrect: false,
          onChanged: (String value) => _baseUrlEdited = true,
          decoration: InputDecoration(
            labelText: l10n.settingsServerUrl,
            hintText: AppConfig.defaultBaseUrl,
            border: const OutlineInputBorder(),
          ),
        ),
      ),
      // Cold-start indicator: «не проверялся / просыпается / доступен (версия X)
      // / недоступен». A first timeout is never a final failure — the free
      // Render instance simply needs up to 30 seconds to answer.
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: <Widget>[
            if (warmup.isProbing)
              const SizedBox(
                width: 16,
                height: 16,
                child: CircularProgressIndicator(
                  strokeWidth: 2,
                  color: AppColors.accent,
                ),
              )
            else
              Icon(
                _statusIcon(status.phase),
                size: 18,
                color: _statusColor(status.phase),
              ),
            const SizedBox(width: 8),
            Expanded(
              child: Text(
                _statusLabel(l10n, status),
                style: TextStyle(
                  fontSize: 13,
                  color: _statusColor(status.phase),
                ),
              ),
            ),
          ],
        ),
      ),
      if (status.isWarming)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
          child: Text(
            l10n.serverWarmingBody,
            style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
          ),
        ),
      if (status.isReady && status.version != null)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
          child: Text(
            l10n.labelVersion(status.version!),
            style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
          ),
        ),
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16),
        child: Align(
          alignment: Alignment.centerLeft,
          child: FilledButton.icon(
            onPressed: _testing ? null : () => unawaited(_testConnection()),
            icon: _testing
                ? const SizedBox(
                    width: 16,
                    height: 16,
                    child: CircularProgressIndicator(
                      strokeWidth: 2,
                      color: Colors.black,
                    ),
                  )
                : const Icon(Icons.wifi_tethering, size: 18),
            label: Text(l10n.settingsTestConnection),
          ),
        ),
      ),
      if (_inputError != null)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
          child: Text(
            _inputError!,
            style: const TextStyle(color: AppColors.danger, fontSize: 13),
          ),
        ),
      if (status.phase == ServerWarmupPhase.unavailable && status.message != null)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
          child: Text(
            status.message!,
            style: const TextStyle(color: AppColors.danger, fontSize: 13),
          ),
        ),
      if (status.isReady)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 0),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Text(
                l10n.settingsConnectionOk,
                style: const TextStyle(color: AppColors.success, fontSize: 13),
              ),
              Text(
                _translatorReachable
                    ? l10n.settingsTranslatorReachable
                    : l10n.settingsTranslatorUnreachable,
                style: const TextStyle(
                  color: AppColors.textMuted,
                  fontSize: 12,
                ),
              ),
            ],
          ),
        ),
    ];
  }

  String _statusLabel(AppLocalizations l10n, ServerWarmupStatus status) {
    switch (status.phase) {
      case ServerWarmupPhase.unchecked:
        return l10n.settingsServerStatusUnchecked;
      case ServerWarmupPhase.warming:
        return l10n.settingsServerStatusWarming;
      case ServerWarmupPhase.ready:
        return l10n.settingsServerStatusReady;
      case ServerWarmupPhase.unavailable:
        return l10n.settingsServerStatusUnavailable;
    }
  }

  IconData _statusIcon(ServerWarmupPhase phase) {
    switch (phase) {
      case ServerWarmupPhase.unchecked:
        return Icons.help_outline;
      case ServerWarmupPhase.warming:
        return Icons.cloud_sync_outlined;
      case ServerWarmupPhase.ready:
        return Icons.cloud_done_outlined;
      case ServerWarmupPhase.unavailable:
        return Icons.cloud_off_outlined;
    }
  }

  Color _statusColor(ServerWarmupPhase phase) {
    switch (phase) {
      case ServerWarmupPhase.unchecked:
        return AppColors.textMuted;
      case ServerWarmupPhase.warming:
        return AppColors.accent;
      case ServerWarmupPhase.ready:
        return AppColors.success;
      case ServerWarmupPhase.unavailable:
        return AppColors.danger;
    }
  }

  // -------------------------------------------------------------------------
  // reader
  // -------------------------------------------------------------------------

  List<Widget> _readerSection(
    AppLocalizations l10n,
    AppSettings settings,
  ) {
    return <Widget>[
      SectionHeader(title: l10n.settingsReader),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
        child: DropdownButtonFormField<ReaderModePreference>(
          value: settings.readerMode,
          decoration: InputDecoration(
            labelText: l10n.readerMode,
            border: const OutlineInputBorder(),
          ),
          items: <DropdownMenuItem<ReaderModePreference>>[
            DropdownMenuItem<ReaderModePreference>(
              value: ReaderModePreference.auto,
              child: Text(l10n.readerModeAuto),
            ),
            DropdownMenuItem<ReaderModePreference>(
              value: ReaderModePreference.paged,
              child: Text(l10n.readerModePaged),
            ),
            DropdownMenuItem<ReaderModePreference>(
              value: ReaderModePreference.webtoon,
              child: Text(l10n.readerModeWebtoon),
            ),
          ],
          onChanged: (ReaderModePreference? value) {
            if (value == null) {
              return;
            }
            unawaited(
              _apply(
                () => ref.read(settingsStoreProvider).patch(readerMode: value),
              ),
            );
          },
        ),
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
        child: DropdownButtonFormField<int>(
          value: settings.preloadCount,
          decoration: InputDecoration(
            labelText: l10n.settingsPreloadCount,
            border: const OutlineInputBorder(),
          ),
          items: <DropdownMenuItem<int>>[
            for (final option in AppConstants.preloadOptions)
              DropdownMenuItem<int>(value: option, child: Text('$option')),
          ],
          onChanged: (int? value) {
            if (value == null) {
              return;
            }
            unawaited(
              _apply(
                () =>
                    ref.read(settingsStoreProvider).patch(preloadCount: value),
              ),
            );
          },
        ),
      ),
      SwitchListTile(
        title: Text(l10n.settingsAutoTranslate),
        subtitle: Text(l10n.settingsAutoTranslateHint),
        value: settings.autoTranslate,
        onChanged: (bool value) => unawaited(
          _apply(
            () => ref.read(settingsStoreProvider).patch(autoTranslate: value),
          ),
        ),
      ),
    ];
  }

  // -------------------------------------------------------------------------
  // translation
  // -------------------------------------------------------------------------

  List<Widget> _translationSection(
    AppLocalizations l10n,
    AppSettings settings,
  ) {
    return <Widget>[
      SectionHeader(title: l10n.settingsTranslation),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
        child: DropdownButtonFormField<String>(
          value: settings.targetLanguage,
          decoration: InputDecoration(
            labelText: l10n.settingsTargetLanguage,
            border: const OutlineInputBorder(),
          ),
          items: <DropdownMenuItem<String>>[
            for (final code in _targetLanguages)
              DropdownMenuItem<String>(
                value: code,
                child: Text(AppConstants.languageDisplayName(code)),
              ),
          ],
          onChanged: (String? value) {
            if (value == null) {
              return;
            }
            unawaited(
              _apply(
                () => ref
                    .read(settingsStoreProvider)
                    .patch(targetLanguage: value),
              ),
            );
          },
        ),
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
        child: DropdownButtonFormField<ImageQuality>(
          value: settings.imageQuality,
          decoration: InputDecoration(
            labelText: l10n.settingsImageQuality,
            border: const OutlineInputBorder(),
          ),
          items: <DropdownMenuItem<ImageQuality>>[
            DropdownMenuItem<ImageQuality>(
              value: ImageQuality.low,
              child: Text(l10n.settingsQualityLow),
            ),
            DropdownMenuItem<ImageQuality>(
              value: ImageQuality.medium,
              child: Text(l10n.settingsQualityMedium),
            ),
            DropdownMenuItem<ImageQuality>(
              value: ImageQuality.high,
              child: Text(l10n.settingsQualityHigh),
            ),
            DropdownMenuItem<ImageQuality>(
              value: ImageQuality.original,
              child: Text(l10n.settingsQualityOriginal),
            ),
          ],
          onChanged: (ImageQuality? value) {
            if (value == null) {
              return;
            }
            unawaited(
              _apply(
                () =>
                    ref.read(settingsStoreProvider).patch(imageQuality: value),
              ),
            );
          },
        ),
      ),
    ];
  }

  // -------------------------------------------------------------------------
  // appearance
  // -------------------------------------------------------------------------

  List<Widget> _appearanceSection(
    AppLocalizations l10n,
    AppSettings settings,
  ) {
    return <Widget>[
      SectionHeader(title: l10n.settingsAppearance),
      ListTile(dense: true, title: Text(l10n.settingsTheme)),
      RadioListTile<ThemePreference>(
        dense: true,
        value: ThemePreference.dark,
        groupValue: settings.theme,
        title: Text(l10n.settingsThemeDark),
        onChanged: (ThemePreference? value) => _patchTheme(value),
      ),
      RadioListTile<ThemePreference>(
        dense: true,
        value: ThemePreference.light,
        groupValue: settings.theme,
        title: Text(l10n.settingsThemeLight),
        onChanged: (ThemePreference? value) => _patchTheme(value),
      ),
      RadioListTile<ThemePreference>(
        dense: true,
        value: ThemePreference.system,
        groupValue: settings.theme,
        title: Text(l10n.settingsThemeSystem),
        onChanged: (ThemePreference? value) => _patchTheme(value),
      ),
      ListTile(dense: true, title: Text(l10n.settingsLanguage)),
      RadioListTile<String>(
        dense: true,
        value: 'ru',
        groupValue: settings.locale,
        title: Text(l10n.settingsLanguageRu),
        onChanged: (String? value) => _patchLocale(value),
      ),
      RadioListTile<String>(
        dense: true,
        value: 'en',
        groupValue: settings.locale,
        title: Text(l10n.settingsLanguageEn),
        onChanged: (String? value) => _patchLocale(value),
      ),
      RadioListTile<String>(
        dense: true,
        value: 'system',
        groupValue: settings.locale,
        title: Text(l10n.settingsLanguageSystem),
        onChanged: (String? value) => _patchLocale(value),
      ),
    ];
  }

  // -------------------------------------------------------------------------
  // cache
  // -------------------------------------------------------------------------

  List<Widget> _cacheSection(AppLocalizations l10n) {
    final stats = _cacheStats;
    final imageBytes = _imageCacheBytes;
    return <Widget>[
      SectionHeader(title: l10n.settingsCache),
      ListTile(
        leading: const Icon(Icons.translate, color: AppColors.textMuted),
        title: Text(l10n.settingsCacheTranslation),
        subtitle: Text(
          stats == null
              ? l10n.labelLoading
              : '${Formatters.fileSize(stats.bytes)} · '
                    '${Formatters.compactCount(stats.entries)}',
        ),
      ),
      ListTile(
        leading: const Icon(Icons.image_outlined, color: AppColors.textMuted),
        title: Text(l10n.settingsCache),
        subtitle: Text(
          imageBytes == null
              ? l10n.labelLoading
              : Formatters.fileSize(imageBytes),
        ),
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
        child: Align(
          alignment: Alignment.centerLeft,
          child: FilledButton.icon(
            onPressed: _clearingCache
                ? null
                : () => unawaited(_confirmClearCache()),
            icon: const Icon(Icons.delete_outline, size: 18),
            label: Text(l10n.settingsClearCache),
          ),
        ),
      ),
    ];
  }

  // -------------------------------------------------------------------------
  // profile / about
  // -------------------------------------------------------------------------

  List<Widget> _profileSection(AppLocalizations l10n) {
    return <Widget>[
      SectionHeader(title: l10n.settingsProfile),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
        child: TextField(
          controller: _nicknameController,
          decoration: InputDecoration(
            labelText: l10n.settingsNickname,
            border: const OutlineInputBorder(),
          ),
        ),
      ),
      Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16),
        child: Align(
          alignment: Alignment.centerLeft,
          child: FilledButton.icon(
            onPressed: () => unawaited(_saveProfile()),
            icon: const Icon(Icons.person_outline, size: 18),
            label: Text(l10n.settingsSaveProfile),
          ),
        ),
      ),
    ];
  }

  List<Widget> _aboutSection(AppLocalizations l10n) {
    return <Widget>[
      SectionHeader(title: l10n.settingsAbout),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
        child: Text(
          l10n.settingsAboutBody,
          style: const TextStyle(color: AppColors.textMuted, fontSize: 13),
        ),
      ),
      ListTile(
        title: Text(AppConfig.appName),
        subtitle: Text(l10n.labelVersion(AppConfig.appVersion)),
      ),
      ListTile(
        title: Text(l10n.labelLicense),
        subtitle: Text(AppConfig.license),
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
        child: Text(
          l10n.settingsDisclaimer,
          style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
        ),
      ),
    ];
  }

  // -------------------------------------------------------------------------
  // actions
  // -------------------------------------------------------------------------

  void _patchTheme(ThemePreference? value) {
    if (value == null) {
      return;
    }
    unawaited(
      _apply(() => ref.read(settingsStoreProvider).patch(theme: value)),
    );
  }

  void _patchLocale(String? value) {
    if (value == null) {
      return;
    }
    unawaited(
      _apply(() => ref.read(settingsStoreProvider).patch(locale: value)),
    );
  }

  /// Runs a settings write and re-reads the store afterwards, because
  /// `SettingsStore` is a `ChangeNotifier` that `settingsProvider` cannot
  /// observe directly.
  Future<void> _apply(Future<void> Function() action) async {
    await action();
    if (!mounted) {
      return;
    }
    setState(() {});
  }

  Future<void> _loadCacheStats() async {
    try {
      final stats = await ref.read(translateRepositoryProvider).cacheStats();
      final bytes = await ref.read(downloadManagerProvider).cacheSizeBytes();
      if (!mounted) {
        return;
      }
      setState(() {
        _cacheStats = stats;
        _imageCacheBytes = bytes;
      });
    } catch (_) {
      // Stats are cosmetic; a failure leaves the placeholders in place.
    }
  }

  /// Reused probe client for [normalised].
  ///
  /// [ApiClient] classifies the *first* fast transport failure of an instance as
  /// a cold start and the following ones as real errors; creating a new client
  /// per attempt would keep reporting «просыпается» for a wrong address.
  ApiClient _probeClientFor(String normalised) {
    final current = _probeClient;
    if (current != null && _probeClientBaseUrl == normalised) {
      return current;
    }
    current?.close();
    final client = ApiClient(baseUrl: normalised);
    final token = ref.read(settingsStoreProvider).settings.token;
    if (token != null && token.isNotEmpty) {
      client.setToken(token);
    }
    _probeClient = client;
    _probeClientBaseUrl = normalised;
    return client;
  }

  Future<void> _testConnection() async {
    final l10n = AppLocalizations.of(context);
    final normalised = AppConfig.normaliseBaseUrl(_baseUrlController.text);
    if (normalised == null) {
      setState(() => _inputError = l10n.settingsConnectionFailed);
      return;
    }
    setState(() {
      _testing = true;
      _inputError = null;
    });
    try {
      await ref.read(settingsStoreProvider).patch(
            baseUrl: normalised,
            // Only an address the user chose may override the build-time
            // `--dart-define` default on the next launch.
            baseUrlUserSet:
                _baseUrlEdited || normalised != AppConfig.defaultBaseUrl,
          );
    } catch (_) {
      // A persistence failure must not stop the connectivity test.
    }
    ref.invalidate(apiClientProvider);

    final warmup = ref.read(serverWarmupProvider);
    final result = await warmup.warmUp(client: _probeClientFor(normalised));
    if (!mounted) {
      return;
    }
    final health = result.health;
    setState(() {
      _testing = false;
      _translatorReachable =
          health != null && _translatorFromHealth(health);
    });
    if (result.isReady) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(l10n.settingsConnectionOk),
          duration: AppConstants.toastDuration,
        ),
      );
    }
  }

  Future<void> _confirmClearCache() async {
    final l10n = AppLocalizations.of(context);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: Text(l10n.settingsClearCache),
        content: Text(l10n.settingsClearCacheConfirm),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: Text(l10n.actionCancel),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: Text(l10n.actionClear),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) {
      return;
    }
    setState(() {
      _clearingCache = true;
    });
    try {
      await ref.read(translateRepositoryProvider).clearCache(olderThanDays: null);
      await ref.read(downloadManagerProvider).clearCache();
      await _loadCacheStats();
    } catch (_) {
      // Best effort.
    }
    if (!mounted) {
      return;
    }
    setState(() {
      _clearingCache = false;
    });
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(l10n.settingsCacheCleared),
        duration: AppConstants.toastDuration,
      ),
    );
  }

  Future<void> _saveProfile() async {
    final value = _nicknameController.text.trim();
    if (value.isEmpty) {
      await _apply(
        () => ref.read(settingsStoreProvider).patch(clearNickname: true),
      );
    } else {
      await _apply(
        () => ref.read(settingsStoreProvider).patch(nickname: value),
      );
    }
  }

  bool _translatorFromHealth(Map<String, dynamic> health) {
    final Object? raw =
        health['translator'] ?? health['translator_available'] ??
        health['translation'];
    if (raw is bool) {
      return raw;
    }
    if (raw is Map) {
      final Object? value =
          raw['available'] ?? raw['healthy'] ?? raw['ok'] ?? raw['status'];
      if (value is bool) {
        return value;
      }
      if (value is String) {
        final normalised = value.toLowerCase();
        return normalised == 'ok' ||
            normalised == 'healthy' ||
            normalised == 'available' ||
            normalised == 'up';
      }
    }
    final engines = health['engines'];
    if (engines is List) {
      return engines.isNotEmpty;
    }
    return false;
  }
}
