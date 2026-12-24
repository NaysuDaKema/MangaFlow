import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/shimmer.dart';

/// `/sync` — status + `ETag`, devices, manual conflict resolution, envelope
/// export/import and transport selection (`docs/CONTRACTS.md` §1.7, D-08).
///
/// The screen states the secret policy in plain language: passwords, cookies and
/// tokens are **not** synchronised, and the envelope cannot carry them at all.
class SyncScreen extends ConsumerStatefulWidget {
  const SyncScreen({super.key});

  @override
  ConsumerState<SyncScreen> createState() => _SyncScreenState();
}

class _SyncScreenState extends ConsumerState<SyncScreen> {
  SyncState? _state;
  List<SyncConflict> _conflicts = const <SyncConflict>[];
  SyncEnvelope? _lastEnvelope;

  bool _loading = true;
  bool _busy = false;
  String? _error;
  String? _notice;

  SyncTransport _transport = SyncTransport.http;
  final TextEditingController _importController = TextEditingController();

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) unawaited(_load());
    });
  }

  @override
  void dispose() {
    _importController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.syncTitle),
        actions: <Widget>[
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: l10n.actionRefresh,
            onPressed: _loading ? null : () => unawaited(_load()),
          ),
        ],
      ),
      body: Stack(
        children: <Widget>[
          _body(l10n),
          if (_busy)
            const Positioned(
              left: 0,
              right: 0,
              top: 0,
              child: LinearProgressIndicator(minHeight: 2),
            ),
        ],
      ),
    );
  }

  Widget _body(AppLocalizations l10n) {
    if (_loading && _state == null) {
      return const ListSkeleton(itemHeight: 120);
    }
    if (_error != null && _state == null) {
      return ErrorView(
        message: _error!,
        onRetry: () => unawaited(_load()),
        retryLabel: l10n.actionRetry,
      );
    }

    return ListView(
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 28),
      children: <Widget>[
        if (_notice != null) _noticeCard(l10n, _notice!),
        _secretsCard(l10n),
        const SizedBox(height: 12),
        _statusCard(l10n),
        const SizedBox(height: 12),
        _conflictsCard(l10n),
        const SizedBox(height: 12),
        _transportCard(l10n),
        const SizedBox(height: 12),
        _envelopeCard(l10n),
      ],
    );
  }

  // --------------------------------------------------------------------- cards

  Widget _noticeCard(AppLocalizations l10n, String notice) {
    return Card(
      color: AppColors.surfaceAlt,
      margin: const EdgeInsets.only(bottom: 12),
      child: ListTile(
        leading: const Icon(Icons.info_outline, color: AppColors.accent),
        title: Text(notice),
        trailing: IconButton(
          icon: const Icon(Icons.close),
          tooltip: l10n.actionClose,
          onPressed: () => setState(() => _notice = null),
        ),
      ),
    );
  }

  /// The invariant, in the UI, where the user can actually read it (D-08).
  Widget _secretsCard(AppLocalizations l10n) {
    return Card(
      color: AppColors.surfaceAlt,
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Icon(Icons.lock_outline, color: AppColors.accent, size: 20),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    l10n.syncSecretsTitle,
                    style: const TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 14,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 8),
            Text(
              l10n.syncSecretsBody,
              style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
            ),
            const SizedBox(height: 8),
            Wrap(
              spacing: 6,
              runSpacing: 6,
              children: <Widget>[
                for (final kind in SyncRecordKind.values)
                  Chip(
                    visualDensity: VisualDensity.compact,
                    label: Text(
                      kind.wire,
                      style: const TextStyle(fontSize: 11),
                    ),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }

  Widget _statusCard(AppLocalizations l10n) {
    final state = _state;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    l10n.syncStatus,
                    style: const TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 14,
                    ),
                  ),
                ),
                if (state != null)
                  Text(
                    l10n.syncRevision(state.revision),
                    style: const TextStyle(
                      color: AppColors.textMuted,
                      fontSize: 12,
                    ),
                  ),
              ],
            ),
            const SizedBox(height: 8),
            if (state == null)
              Text(
                l10n.syncStateUnavailable,
                style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
              )
            else ...<Widget>[
              SelectableText(
                l10n.syncEtagLabel(
                  state.etag == null || state.etag!.isEmpty
                      ? l10n.syncEtagMissing
                      : state.etag!,
                ),
                style: const TextStyle(
                  fontFamily: 'monospace',
                  fontSize: 12,
                  color: AppColors.accent,
                ),
              ),
              const SizedBox(height: 4),
              Text(
                l10n.syncDeviceId(state.deviceId),
                style: const TextStyle(
                  color: AppColors.textMuted,
                  fontSize: 11,
                ),
              ),
              if (state.updatedAt != null)
                Text(
                  l10n.syncLastUpdate(
                    state.updatedAt!.toLocal().toString().split('.').first,
                  ),
                  style: const TextStyle(
                    color: AppColors.textMuted,
                    fontSize: 11,
                  ),
                ),
              const SizedBox(height: 10),
              Row(
                children: <Widget>[
                  FilledButton.tonalIcon(
                    onPressed: _busy ? null : () => unawaited(_pull()),
                    icon: const Icon(Icons.download_outlined, size: 18),
                    label: Text(l10n.syncPull),
                  ),
                  const SizedBox(width: 8),
                  OutlinedButton.icon(
                    onPressed: _busy ? null : () => unawaited(_push()),
                    icon: const Icon(Icons.upload_outlined, size: 18),
                    label: Text(l10n.syncPush),
                  ),
                ],
              ),
            ],
            const Divider(height: 24),
            Text(
              l10n.syncDevices,
              style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 13),
            ),
            const SizedBox(height: 6),
            if (state == null || state.devices.isEmpty)
              Text(
                l10n.syncDevicesEmpty,
                style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
              )
            else
              for (final device in state.devices) _deviceRow(l10n, device),
          ],
        ),
      ),
    );
  }

  Widget _deviceRow(AppLocalizations l10n, SyncDevice device) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: <Widget>[
          Icon(
            device.isCurrent ? Icons.smartphone : Icons.devices_other,
            size: 18,
            color: device.isCurrent ? AppColors.accent : AppColors.textMuted,
          ),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              device.name.isEmpty ? device.id : device.name,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(fontSize: 13),
            ),
          ),
          if (device.platform.isNotEmpty)
            Text(
              device.platform,
              style: const TextStyle(color: AppColors.textMuted, fontSize: 11),
            ),
          if (device.isCurrent) ...<Widget>[
            const SizedBox(width: 8),
            Text(
              l10n.syncCurrentDevice,
              style: const TextStyle(color: AppColors.accent, fontSize: 11),
            ),
          ],
        ],
      ),
    );
  }

  Widget _conflictsCard(AppLocalizations l10n) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Icon(Icons.call_split, size: 20, color: AppColors.danger),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    l10n.syncConflicts,
                    style: const TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 14,
                    ),
                  ),
                ),
                Text(
                  '${_conflicts.length}',
                  style: const TextStyle(
                    color: AppColors.textMuted,
                    fontSize: 13,
                  ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Text(
              l10n.syncConflictHint,
              style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
            ),
            const SizedBox(height: 10),
            if (_conflicts.isEmpty)
              SizedBox(
                height: 140,
                child: EmptyView(
                  title: l10n.syncConflictNone,
                  subtitle: l10n.syncConflictNoneSubtitle,
                  icon: Icons.check_circle_outline,
                ),
              )
            else ...<Widget>[
              for (final conflict in _conflicts) _conflictTile(l10n, conflict),
              if (_conflicts.length > 1)
                Align(
                  alignment: Alignment.centerRight,
                  child: ConstrainedBox(
                    constraints:
                        const BoxConstraints(minWidth: 48, minHeight: 48),
                    child: TextButton.icon(
                      onPressed: _busy
                          ? null
                          : () => unawaited(_resolveAllKeepBoth()),
                      icon: const Icon(Icons.done_all, size: 16),
                      label: Text(l10n.syncKeepBothAll),
                    ),
                  ),
                ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _conflictTile(AppLocalizations l10n, SyncConflict conflict) {
    return Card(
      color: AppColors.surfaceAlt,
      margin: const EdgeInsets.only(top: 10),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              '${conflict.kind.wire} · ${conflict.key}',
              style: const TextStyle(
                fontWeight: FontWeight.w600,
                fontSize: 13,
              ),
            ),
            const SizedBox(height: 6),
            for (final version in conflict.versions)
              Padding(
                padding: const EdgeInsets.only(bottom: 6),
                child: Row(
                  children: <Widget>[
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: <Widget>[
                          Text(
                            version.deviceId.isEmpty
                                ? l10n.labelUnknown
                                : version.deviceId,
                            style: const TextStyle(fontSize: 12),
                          ),
                          Text(
                            version.updatedAt == null
                                ? l10n.labelUnknown
                                : version.updatedAt!
                                    .toLocal()
                                    .toString()
                                    .split('.')
                                    .first,
                            style: const TextStyle(
                              color: AppColors.textMuted,
                              fontSize: 11,
                            ),
                          ),
                          Text(
                            jsonEncode(version.data),
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              color: AppColors.textMuted,
                              fontFamily: 'monospace',
                              fontSize: 10,
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(width: 8),
                    // 48 dp target (D-15).
                    ConstrainedBox(
                      constraints:
                          const BoxConstraints(minWidth: 48, minHeight: 48),
                      child: OutlinedButton(
                        onPressed: _busy
                            ? null
                            : () => unawaited(_resolveManual(conflict, version)),
                        child: Text(l10n.syncChooseVersion),
                      ),
                    ),
                  ],
                ),
              ),
            Align(
              alignment: Alignment.centerRight,
              child: ConstrainedBox(
                constraints:
                    const BoxConstraints(minWidth: 48, minHeight: 48),
                child: TextButton.icon(
                  onPressed:
                      _busy ? null : () => unawaited(_resolveKeepBoth(conflict)),
                  icon: const Icon(Icons.merge_type, size: 16),
                  label: Text(l10n.syncKeepBoth),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _transportCard(AppLocalizations l10n) {
    final available = _state?.transports ?? const <SyncTransport>[];
    final options = available.isEmpty ? SyncTransport.values : available;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              l10n.syncTransport,
              style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
            ),
            const SizedBox(height: 6),
            for (final transport in options)
              RadioListTile<SyncTransport>(
                value: transport,
                groupValue: _transport,
                dense: true,
                contentPadding: EdgeInsets.zero,
                onChanged: (SyncTransport? value) {
                  if (value != null) setState(() => _transport = value);
                },
                title: Text(_transportLabel(l10n, transport)),
                subtitle: Text(
                  _transportHint(l10n, transport),
                  style: const TextStyle(fontSize: 11),
                ),
              ),
          ],
        ),
      ),
    );
  }

  String _transportLabel(AppLocalizations l10n, SyncTransport transport) {
    switch (transport) {
      case SyncTransport.http:
        return l10n.syncTransportHttp;
      case SyncTransport.folder:
        return l10n.syncTransportFolder;
      case SyncTransport.git:
        return l10n.syncTransportGit;
      case SyncTransport.opds:
        return l10n.syncTransportOpds;
    }
  }

  String _transportHint(AppLocalizations l10n, SyncTransport transport) {
    switch (transport) {
      case SyncTransport.http:
        return l10n.syncTransportHttpHint;
      case SyncTransport.folder:
        return l10n.syncTransportFolderHint;
      case SyncTransport.git:
        return l10n.syncTransportGitHint;
      case SyncTransport.opds:
        return l10n.syncTransportOpdsHint;
    }
  }

  Widget _envelopeCard(AppLocalizations l10n) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              l10n.syncEnvelope,
              style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 14),
            ),
            const SizedBox(height: 6),
            Text(
              l10n.syncEnvelopeHint,
              style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
            ),
            const SizedBox(height: 10),
            Row(
              children: <Widget>[
                FilledButton.tonalIcon(
                  onPressed: _busy ? null : () => unawaited(_export()),
                  icon: const Icon(Icons.ios_share, size: 18),
                  label: Text(l10n.syncExport),
                ),
                const SizedBox(width: 8),
                OutlinedButton.icon(
                  onPressed: _busy ? null : () => unawaited(_importFromField()),
                  icon: const Icon(Icons.file_download_outlined, size: 18),
                  label: Text(l10n.syncImport),
                ),
              ],
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _importController,
              minLines: 2,
              maxLines: 6,
              style: const TextStyle(fontFamily: 'monospace', fontSize: 11),
              decoration: InputDecoration(
                labelText: l10n.syncImportLabel,
                hintText: l10n.syncImportHint,
                border: const OutlineInputBorder(),
              ),
            ),
            if (_lastEnvelope != null) ...<Widget>[
              const Divider(height: 24),
              Text(
                l10n.syncEnvelopeRecords(_lastEnvelope!.records.length),
                style: const TextStyle(fontSize: 12),
              ),
              Text(
                l10n.syncEnvelopeChecksum(
                  _lastEnvelope!.checksum ?? l10n.syncEtagMissing,
                ),
                style: const TextStyle(
                  fontFamily: 'monospace',
                  fontSize: 11,
                  color: AppColors.textMuted,
                ),
              ),
              const SizedBox(height: 8),
              Align(
                alignment: Alignment.centerRight,
                child: ConstrainedBox(
                  constraints:
                      const BoxConstraints(minWidth: 48, minHeight: 48),
                  child: TextButton.icon(
                    onPressed: () => unawaited(_copyEnvelope()),
                    icon: const Icon(Icons.copy, size: 16),
                    label: Text(l10n.syncCopyEnvelope),
                  ),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  // --------------------------------------------------------------------- data

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final repository = ref.read(syncRepositoryProvider);
      final state = await repository.state();
      final pulled = await repository.pull(etag: state.etag);
      if (!mounted) return;
      final envelope = pulled.envelope;
      setState(() {
        _state = state;
        _transport = state.transport;
        _conflicts = envelope == null
            ? const <SyncConflict>[]
            : detectSyncConflicts(envelope.records);
        _loading = false;
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _error = error.message;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _error = AppLocalizations.of(context).labelError;
        _loading = false;
      });
    }
  }

  Future<void> _pull() async {
    final l10n = AppLocalizations.of(context);
    setState(() => _busy = true);
    try {
      final result = await ref
          .read(syncRepositoryProvider)
          .pull(etag: _state?.etag);
      if (!mounted) return;
      setState(() {
        _busy = false;
        if (result.notModified) {
          _notice = l10n.syncNotModified;
        } else {
          final envelope = result.envelope;
          _lastEnvelope = envelope;
          _conflicts = envelope == null
              ? const <SyncConflict>[]
              : detectSyncConflicts(envelope.records);
          _notice = l10n.syncPullDone(envelope?.records.length ?? 0);
        }
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = error.message;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = AppLocalizations.of(context).labelError;
      });
    }
  }

  Future<void> _push() async {
    final l10n = AppLocalizations.of(context);
    final envelope = _lastEnvelope;
    if (envelope == null) {
      setState(() => _notice = l10n.syncNothingToPush);
      return;
    }
    setState(() => _busy = true);
    try {
      final result = await ref
          .read(syncRepositoryProvider)
          .push(envelope, etag: _state?.etag);
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = result.revisionMoved
            ? l10n.syncRevisionMoved
            : l10n.syncPushDone(result.applied);
      });
      if (result.revisionMoved) await _load();
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = error.message;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = AppLocalizations.of(context).labelError;
      });
    }
  }

  Future<void> _resolveManual(
    SyncConflict conflict,
    SyncRecord version,
  ) async {
    await _resolve(
      conflict,
      SyncResolutionChoice(
        kind: conflict.kind,
        key: conflict.key,
        winnerDeviceId: version.deviceId,
        resolution: SyncResolution.manual,
      ),
    );
  }

  Future<void> _resolveKeepBoth(SyncConflict conflict) async {
    await _resolve(
      conflict,
      SyncResolutionChoice(
        kind: conflict.kind,
        key: conflict.key,
        winnerDeviceId: conflict.newest.deviceId,
        resolution: SyncResolution.keepBoth,
      ),
    );
  }

  Future<void> _resolve(
    SyncConflict conflict,
    SyncResolutionChoice choice,
  ) async {
    final l10n = AppLocalizations.of(context);
    setState(() => _busy = true);

    // `POST /sync/resolve` takes ONE resolution per request (CONTRACTS §2.6), so
    // a batch is a sequence of calls. `resolveAll` never throws: a failure on one
    // conflict must not roll back the ones already applied, and the user has to
    // see the partial result.
    final outcome = await ref
        .read(syncRepositoryProvider)
        .resolveAll(<SyncResolutionChoice>[choice]);
    if (!mounted) return;

    // Apply locally only what the backend actually accepted; the server stays
    // canonical and the next pull confirms the same outcome.
    final records = _lastEnvelope?.records ?? const <SyncRecord>[];
    final applied = applySyncResolutions(records, outcome.succeeded);

    setState(() {
      _busy = false;
      if (outcome.succeeded.isNotEmpty) {
        _conflicts = detectSyncConflicts(applied);
        _lastEnvelope = _lastEnvelope?.copyWith(records: applied);
      }
      _notice = outcome.hasFailures
          ? l10n.syncResolvePartial(
              outcome.succeededCount,
              outcome.failedCount,
              outcome.firstFailureMessage ?? l10n.labelError,
            )
          : l10n.syncConflictResolved;
    });
  }

  /// Resolves every conflict the user has not decided yet, one request each.
  ///
  /// "Keep both" is the safe default: it never discards a version the user might
  /// have wanted, and the backend records the decision either way.
  Future<void> _resolveAllKeepBoth() async {
    final l10n = AppLocalizations.of(context);
    final pending = _conflicts;
    if (pending.isEmpty) return;

    setState(() => _busy = true);
    final choices = <SyncResolutionChoice>[
      for (final conflict in pending)
        SyncResolutionChoice(
          kind: conflict.kind,
          key: conflict.key,
          winnerDeviceId: conflict.newest.deviceId,
          resolution: SyncResolution.keepBoth,
        ),
    ];
    final outcome = await ref.read(syncRepositoryProvider).resolveAll(choices);
    if (!mounted) return;

    final records = _lastEnvelope?.records ?? const <SyncRecord>[];
    final applied = applySyncResolutions(records, outcome.succeeded);
    setState(() {
      _busy = false;
      if (outcome.succeeded.isNotEmpty) {
        _conflicts = detectSyncConflicts(applied);
        _lastEnvelope = _lastEnvelope?.copyWith(records: applied);
      }
      _notice = outcome.hasFailures
          ? l10n.syncResolvePartial(
              outcome.succeededCount,
              outcome.failedCount,
              outcome.firstFailureMessage ?? l10n.labelError,
            )
          : l10n.syncConflictResolved;
    });
  }

  Future<void> _export() async {
    final l10n = AppLocalizations.of(context);
    setState(() => _busy = true);
    try {
      final envelope = await ref
          .read(syncRepositoryProvider)
          .export(transport: _transport);
      if (!mounted) return;
      setState(() {
        _busy = false;
        _lastEnvelope = envelope;
        _notice = l10n.syncExportDone(envelope.records.length);
      });
      await _copyEnvelope(silent: true);
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = error.message;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = AppLocalizations.of(context).labelError;
      });
    }
  }

  Future<void> _importFromField() async {
    final l10n = AppLocalizations.of(context);
    final raw = _importController.text.trim();
    if (raw.isEmpty) {
      setState(() => _notice = l10n.syncImportEmpty);
      return;
    }
    setState(() => _busy = true);
    try {
      final envelope =
          await ref.read(syncRepositoryProvider).import(raw, transport: _transport);
      if (!mounted) return;
      setState(() {
        _busy = false;
        _lastEnvelope = envelope;
        _conflicts = detectSyncConflicts(envelope.records);
        _notice = l10n.syncImportDone(envelope.records.length);
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = error.message;
      });
    } on SyncValidationException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = error.message;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _busy = false;
        _notice = AppLocalizations.of(context).labelError;
      });
    }
  }

  Future<void> _copyEnvelope({bool silent = false}) async {
    final envelope = _lastEnvelope;
    if (envelope == null) return;
    final l10n = AppLocalizations.of(context);
    final payload = const JsonEncoder.withIndent('  ').convert(envelope.toJson());
    await Clipboard.setData(ClipboardData(text: payload));
    if (!mounted) return;
    if (!silent) setState(() => _notice = l10n.syncCopied);
  }
}
