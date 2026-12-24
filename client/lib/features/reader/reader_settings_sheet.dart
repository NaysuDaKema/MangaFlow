import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Opens the per-title reader settings sheet (brief §7).
///
/// Returns the settings as saved, or `null` when the user dismissed the sheet.
Future<PerSeriesReaderSettings?> showReaderSettingsSheet(
  BuildContext context, {
  required String titleId,
  required String titleName,
  bool defaultRightToLeft = false,
}) {
  return showModalBottomSheet<PerSeriesReaderSettings>(
    context: context,
    isScrollControlled: true,
    builder: (sheetContext) => ReaderSettingsSheet(
      titleId: titleId,
      titleName: titleName,
      defaultRightToLeft: defaultRightToLeft,
    ),
  );
}

/// Reader settings **for one title**, with an explicit fallback to the global
/// settings (`GET|PUT /library/settings/per-series/{title_id}`).
///
/// Every control carries a three-state marker: "глобально" (inherited), an
/// explicit value, or reset. That is the whole point of the nullable fields in
/// [PerSeriesReaderSettings] — an untouched override must stay untouched.
class ReaderSettingsSheet extends ConsumerStatefulWidget {
  const ReaderSettingsSheet({
    super.key,
    required this.titleId,
    required this.titleName,
    this.defaultRightToLeft = false,
  });

  final String titleId;
  final String titleName;

  /// Content-type default used when neither the title nor the globals set RTL.
  final bool defaultRightToLeft;

  @override
  ConsumerState<ReaderSettingsSheet> createState() =>
      _ReaderSettingsSheetState();
}

class _ReaderSettingsSheetState extends ConsumerState<ReaderSettingsSheet> {
  PerSeriesReaderSettings _settings = PerSeriesReaderSettings.empty;
  bool _loading = true;
  bool _saving = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) unawaited(_load());
    });
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    final globals = ref.watch(settingsProvider);
    final resolved = _settings.resolve(
      globalMode: globals.readerMode,
      globalFit: ReaderFit.contain,
      globalBrightness: 1.0,
      globalRtl: widget.defaultRightToLeft,
      globalPreloadCount: globals.preloadCount,
    );

    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        l10n.readerSettingsTitle,
                        style: const TextStyle(
                          fontWeight: FontWeight.w700,
                          fontSize: 16,
                        ),
                      ),
                      Text(
                        widget.titleName,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          color: AppColors.textMuted,
                          fontSize: 12,
                        ),
                      ),
                    ],
                  ),
                ),
                if (_saving)
                  const Padding(
                    padding: EdgeInsets.all(8),
                    child: SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    ),
                  ),
              ],
            ),
            const SizedBox(height: 8),
            if (_loading)
              const Padding(
                padding: EdgeInsets.all(24),
                child: Center(child: CircularProgressIndicator()),
              )
            else ...<Widget>[
              Text(
                l10n.readerSettingsOverrides(_settings.overrideCount),
                style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
              ),
              const SizedBox(height: 8),
              Flexible(
                child: SingleChildScrollView(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      _modeSection(l10n, globals.readerMode),
                      _fitSection(l10n),
                      _brightnessSection(l10n, resolved.brightness),
                      _rtlSection(l10n, resolved.rtl),
                      _preloadSection(l10n, globals.preloadCount),
                    ],
                  ),
                ),
              ),
              if (_error != null)
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: Text(
                    _error!,
                    style: const TextStyle(color: AppColors.danger, fontSize: 12),
                  ),
                ),
              const SizedBox(height: 12),
              Row(
                children: <Widget>[
                  Expanded(
                    child: SizedBox(
                      height: 48,
                      child: OutlinedButton.icon(
                        onPressed: _saving ? null : () => unawaited(_reset()),
                        icon: const Icon(Icons.restart_alt, size: 18),
                        label: Text(l10n.readerSettingsReset),
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  Expanded(
                    child: SizedBox(
                      height: 48,
                      child: FilledButton(
                        onPressed: _saving ? null : () => unawaited(_save()),
                        child: Text(l10n.actionSave),
                      ),
                    ),
                  ),
                ],
              ),
            ],
          ],
        ),
      ),
    );
  }

  // ----------------------------------------------------------------- sections

  Widget _section({
    required String title,
    required Widget child,
    required bool overridden,
    required AppLocalizations l10n,
  }) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Row(
            children: <Widget>[
              Text(
                title,
                style: const TextStyle(
                  fontWeight: FontWeight.w600,
                  fontSize: 13,
                ),
              ),
              const SizedBox(width: 8),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1),
                decoration: BoxDecoration(
                  color: overridden ? AppColors.accent : AppColors.surfaceAlt,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Text(
                  overridden
                      ? l10n.readerSettingsOverride
                      : l10n.readerSettingsGlobal,
                  style: TextStyle(
                    color: overridden ? Colors.black : AppColors.textMuted,
                    fontSize: 10,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          child,
        ],
      ),
    );
  }

  Widget _modeSection(AppLocalizations l10n, ReaderModePreference globalMode) {
    return _section(
      title: l10n.readerSettingsMode,
      overridden: _settings.mode != null,
      l10n: l10n,
      child: Wrap(
        spacing: 8,
        children: <Widget>[
          for (final mode in ReaderModePreference.values)
            ChoiceChip(
              label: Text(_modeLabel(l10n, mode)),
              selected: (_settings.mode ?? globalMode) == mode,
              onSelected: (_) => setState(
                () => _settings = _settings.copyWith(mode: mode),
              ),
            ),
        ],
      ),
    );
  }

  Widget _fitSection(AppLocalizations l10n) {
    return _section(
      title: l10n.readerSettingsFit,
      overridden: _settings.fit != null,
      l10n: l10n,
      child: Wrap(
        spacing: 8,
        runSpacing: 6,
        children: <Widget>[
          for (final fit in ReaderFit.values)
            ChoiceChip(
              label: Text(_fitLabel(l10n, fit)),
              selected: (_settings.fit ?? ReaderFit.contain) == fit,
              onSelected: (_) => setState(
                () => _settings = _settings.copyWith(fit: fit),
              ),
            ),
        ],
      ),
    );
  }

  Widget _brightnessSection(AppLocalizations l10n, double resolved) {
    return _section(
      title: l10n.readerSettingsBrightness,
      overridden: _settings.brightness != null,
      l10n: l10n,
      child: Row(
        children: <Widget>[
          const Icon(Icons.brightness_low, size: 18),
          Expanded(
            child: Slider(
              value: resolved.clamp(0.2, 1.0).toDouble(),
              min: 0.2,
              max: 1.0,
              divisions: 16,
              label: '${(resolved * 100).round()}%',
              onChanged: (double value) => setState(
                () => _settings = _settings.copyWith(brightness: value),
              ),
            ),
          ),
          const Icon(Icons.brightness_high, size: 18),
        ],
      ),
    );
  }

  Widget _rtlSection(AppLocalizations l10n, bool resolved) {
    return _section(
      title: l10n.readerSettingsRtl,
      overridden: _settings.rtl != null,
      l10n: l10n,
      child: SwitchListTile(
        contentPadding: EdgeInsets.zero,
        value: resolved,
        onChanged: (bool value) => setState(
          () => _settings = _settings.copyWith(rtl: value),
        ),
        title: Text(resolved ? l10n.readerSettingsRtlOn : l10n.readerSettingsRtlOff),
        subtitle: Text(
          l10n.readerSettingsRtlHint,
          style: const TextStyle(fontSize: 11),
        ),
      ),
    );
  }

  Widget _preloadSection(AppLocalizations l10n, int global) {
    final value = _settings.preloadCount ?? global;
    return _section(
      title: l10n.readerSettingsPreload,
      overridden: _settings.preloadCount != null,
      l10n: l10n,
      child: Wrap(
        spacing: 8,
        children: <Widget>[
          for (final option in <int>[1, 2, 3, 5, 8])
            ChoiceChip(
              label: Text('$option'),
              selected: value == option,
              onSelected: (_) => setState(
                () => _settings = _settings.copyWith(preloadCount: option),
              ),
            ),
        ],
      ),
    );
  }

  String _modeLabel(AppLocalizations l10n, ReaderModePreference mode) {
    switch (mode) {
      case ReaderModePreference.auto:
        return l10n.readerModeAuto;
      case ReaderModePreference.paged:
        return l10n.readerModePaged;
      case ReaderModePreference.webtoon:
        return l10n.readerModeWebtoon;
    }
  }

  String _fitLabel(AppLocalizations l10n, ReaderFit fit) {
    switch (fit) {
      case ReaderFit.contain:
        return l10n.readerFitContain;
      case ReaderFit.cover:
        return l10n.readerFitCover;
      case ReaderFit.width:
        return l10n.readerFitWidth;
      case ReaderFit.height:
        return l10n.readerFitHeight;
      case ReaderFit.original:
        return l10n.readerFitOriginal;
    }
  }

  // --------------------------------------------------------------------- data

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    final repository = ref.read(perSeriesRepositoryProvider);
    // The local cache answers instantly and works offline; the network refresh
    // then replaces it when it succeeds.
    final cached = repository.cached(widget.titleId);
    if (mounted) {
      setState(() {
        _settings = cached;
        _loading = false;
      });
    }
    final loaded = await repository.load(widget.titleId);
    if (!mounted) return;
    setState(() => _settings = loaded);
  }

  Future<void> _save() async {
    setState(() {
      _saving = true;
      _error = null;
    });
    try {
      final saved = await ref
          .read(perSeriesRepositoryProvider)
          .save(_settings.copyWith(titleId: widget.titleId));
      if (!mounted) return;
      setState(() {
        _settings = saved;
        _saving = false;
      });
      Navigator.of(context).pop(saved);
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _error = AppLocalizations.of(context).labelError;
      });
    }
  }

  Future<void> _reset() async {
    setState(() => _saving = true);
    final cleared =
        await ref.read(perSeriesRepositoryProvider).clear(widget.titleId);
    if (!mounted) return;
    setState(() {
      _settings = cleared;
      _saving = false;
    });
    Navigator.of(context).pop(cleared);
  }
}
