import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/data/repositories/cbz_repository.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/shimmer.dart';
import 'package:url_launcher/url_launcher.dart';

/// CBZ export/import screen (D-13).
///
/// Export works on downloaded chapters and writes a `ComicInfo.xml`-carrying
/// archive next to the download cache. Import unpacks a CBZ into the offline
/// chapter layout under a `localfolder:` id, which is how such chapters enter
/// the library without a backend round trip.
class CbzScreen extends ConsumerStatefulWidget {
  const CbzScreen({super.key});

  @override
  ConsumerState<CbzScreen> createState() => _CbzScreenState();
}

class _CbzScreenState extends ConsumerState<CbzScreen> {
  List<DownloadRecord> _downloads = const <DownloadRecord>[];
  List<File> _candidates = const <File>[];
  final TextEditingController _importPath = TextEditingController();
  final Set<String> _busy = <String>{};

  bool _loadingCandidates = true;
  bool _loadingDownloads = true;
  String? _candidatesError;
  String? _notice;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      unawaited(_loadDownloads());
      unawaited(_loadCandidates());
    });
  }

  @override
  void dispose() {
    _importPath.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    return Scaffold(
      appBar: AppBar(
        title: Text(l10n.cbzTitle),
        actions: <Widget>[
          IconButton(
            icon: const Icon(Icons.refresh),
            tooltip: l10n.actionRefresh,
            onPressed: () => unawaited(_reloadAll()),
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(14, 12, 14, 28),
        children: <Widget>[
          if (_notice != null) _noticeCard(l10n, _notice!),
          _exportCard(l10n),
          const SizedBox(height: 12),
          _importCard(l10n),
        ],
      ),
    );
  }

  Widget _noticeCard(AppLocalizations l10n, String notice) {
    return Card(
      color: AppColors.surfaceAlt,
      margin: const EdgeInsets.only(bottom: 12),
      child: ListTile(
        leading: const Icon(Icons.info_outline, color: AppColors.accent),
        title: Text(notice, style: const TextStyle(fontSize: 13)),
        trailing: IconButton(
          icon: const Icon(Icons.close),
          tooltip: l10n.actionClose,
          onPressed: () => setState(() => _notice = null),
        ),
      ),
    );
  }

  // -------------------------------------------------------------------- export

  Widget _exportCard(AppLocalizations l10n) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Icon(Icons.archive_outlined, size: 20, color: AppColors.accent),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    l10n.cbzExportSection,
                    style: const TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 14,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Text(
              l10n.cbzExportHint,
              style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
            ),
            const SizedBox(height: 10),
            if (_loadingDownloads)
              const ListSkeleton(count: 3, itemHeight: 64)
            else if (_downloads.isEmpty)
              SizedBox(
                height: 180,
                child: EmptyView(
                  title: l10n.cbzNoDownloads,
                  subtitle: l10n.cbzNoDownloadsHint,
                  icon: Icons.download_outlined,
                ),
              )
            else
              for (final record in _downloads) _downloadRow(l10n, record),
          ],
        ),
      ),
    );
  }

  Widget _downloadRow(AppLocalizations l10n, DownloadRecord record) {
    final busy = _busy.contains(record.chapterId);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: <Widget>[
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  record.titleName.isEmpty ? record.titleId : record.titleName,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(fontSize: 13),
                ),
                Text(
                  l10n.cbzChapterLine(
                    record.chapterNumber == null
                        ? l10n.labelUnknown
                        : _formatNumber(record.chapterNumber!),
                    record.pagesCount,
                  ),
                  style: const TextStyle(
                    color: AppColors.textMuted,
                    fontSize: 11,
                  ),
                ),
              ],
            ),
          ),
          ConstrainedBox(
            constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
            child: TextButton.icon(
              onPressed: busy ? null : () => unawaited(_export(record)),
              icon: busy
                  ? const SizedBox(
                      width: 16,
                      height: 16,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : const Icon(Icons.ios_share, size: 16),
              label: Text(l10n.cbzExportButton),
            ),
          ),
        ],
      ),
    );
  }

  // -------------------------------------------------------------------- import

  Widget _importCard(AppLocalizations l10n) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(14),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Icon(Icons.unarchive_outlined,
                    size: 20, color: AppColors.accent),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    l10n.cbzImportSection,
                    style: const TextStyle(
                      fontWeight: FontWeight.w700,
                      fontSize: 14,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 6),
            Text(
              l10n.cbzImportHint,
              style: const TextStyle(color: AppColors.textMuted, fontSize: 12),
            ),
            const SizedBox(height: 10),
            TextField(
              controller: _importPath,
              decoration: InputDecoration(
                labelText: l10n.cbzImportPathLabel,
                border: const OutlineInputBorder(),
                suffixIcon: IconButton(
                  icon: const Icon(Icons.content_paste),
                  tooltip: l10n.cbzPaste,
                  onPressed: () => unawaited(_pastePath()),
                ),
              ),
            ),
            const SizedBox(height: 8),
            Row(
              children: <Widget>[
                FilledButton.icon(
                  onPressed: _busy.contains('@import')
                      ? null
                      : () => unawaited(_import(_importPath.text)),
                  icon: const Icon(Icons.file_download_outlined, size: 18),
                  label: Text(l10n.cbzImportButton),
                ),
                const SizedBox(width: 8),
                TextButton.icon(
                  onPressed: () => unawaited(_loadCandidates()),
                  icon: const Icon(Icons.folder_open, size: 16),
                  label: Text(l10n.cbzScanFolders),
                ),
              ],
            ),
            const Divider(height: 24),
            Text(
              l10n.cbzFoundFiles,
              style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 13),
            ),
            const SizedBox(height: 6),
            if (_loadingCandidates)
              const ListSkeleton(count: 2, itemHeight: 56)
            else if (_candidatesError != null)
              Text(
                _candidatesError!,
                style: const TextStyle(color: AppColors.danger, fontSize: 12),
              )
            else if (_candidates.isEmpty)
              SizedBox(
                height: 150,
                child: EmptyView(
                  title: l10n.cbzImportEmpty,
                  subtitle: l10n.cbzImportEmptyHint,
                  icon: Icons.folder_off_outlined,
                ),
              )
            else
              for (final file in _candidates) _candidateRow(l10n, file),
            if (AppConfig.isDesktop) ...<Widget>[
              const Divider(height: 24),
              Align(
                alignment: Alignment.centerLeft,
                child: TextButton.icon(
                  onPressed: () => unawaited(_openExportsFolder()),
                  icon: const Icon(Icons.folder_outlined, size: 16),
                  label: Text(l10n.cbzOpenFolder),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _candidateRow(AppLocalizations l10n, File file) {
    final busy = _busy.contains(file.path);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: Row(
        children: <Widget>[
          Expanded(
            child: Text(
              file.uri.pathSegments.last,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(fontSize: 12),
            ),
          ),
          ConstrainedBox(
            constraints: const BoxConstraints(minWidth: 48, minHeight: 48),
            child: TextButton(
              onPressed: busy ? null : () => unawaited(_import(file.path)),
              child: busy
                  ? const SizedBox(
                      width: 16,
                      height: 16,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    )
                  : Text(l10n.cbzImportButton),
            ),
          ),
        ],
      ),
    );
  }

  // ---------------------------------------------------------------------- data

  Future<void> _reloadAll() async {
    await Future.wait<void>(<Future<void>>[_loadDownloads(), _loadCandidates()]);
  }

  Future<void> _loadDownloads() async {
    setState(() => _loadingDownloads = true);
    final records = ref.read(localStoreProvider).downloads;
    if (!mounted) return;
    setState(() {
      _downloads = records;
      _loadingDownloads = false;
    });
  }

  Future<void> _loadCandidates() async {
    setState(() {
      _loadingCandidates = true;
      _candidatesError = null;
    });
    try {
      final files = await ref.read(cbzRepositoryProvider).listImportCandidates();
      if (!mounted) return;
      setState(() {
        _candidates = files;
        _loadingCandidates = false;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _candidatesError = '$error';
        _loadingCandidates = false;
      });
    }
  }

  Future<void> _export(DownloadRecord record) async {
    final l10n = AppLocalizations.of(context);
    setState(() => _busy.add(record.chapterId));
    try {
      final result = await ref.read(cbzRepositoryProvider).export(
            CbzExportRequest.fromRecord(record),
          );
      if (!mounted) return;
      setState(() {
        _busy.remove(record.chapterId);
        _notice = l10n.cbzExportSuccess(result.path, result.pages);
      });
    } on CbzExportException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy.remove(record.chapterId);
        _notice = error.message;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _busy.remove(record.chapterId);
        _notice = l10n.labelError;
      });
    }
  }

  Future<void> _import(String path) async {
    final l10n = AppLocalizations.of(context);
    final trimmed = path.trim();
    if (trimmed.isEmpty) {
      setState(() => _notice = l10n.cbzImportPathEmpty);
      return;
    }
    setState(() => _busy.add('@import'));
    try {
      final file = File(trimmed);
      if (!await file.exists()) {
        throw CbzImportException(l10n.cbzImportMissing(trimmed));
      }
      final result = await ref.read(cbzRepositoryProvider).importFile(file);
      if (!mounted) return;
      setState(() {
        _busy.remove('@import');
        _notice = l10n.cbzImportSuccess(
          result.record.titleName,
          result.pages,
        );
        _importPath.text = '';
      });
      ref.read(libraryRevisionProvider.notifier).state++;
      await _loadDownloads();
    } on CbzImportException catch (error) {
      if (!mounted) return;
      setState(() {
        _busy.remove('@import');
        _notice = error.message;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _busy.remove('@import');
        _notice = '$error';
      });
    }
  }

  Future<void> _pastePath() async {
    final data = await Clipboard.getData(Clipboard.kTextPlain);
    final text = data?.text?.trim();
    if (text == null || text.isEmpty) return;
    _importPath.text = text;
  }

  Future<void> _openExportsFolder() async {
    final l10n = AppLocalizations.of(context);
    try {
      final directory = await ref.read(cbzRepositoryProvider).exportsDirectory();
      final uri = Uri.file(directory.path);
      final opened = await launchUrl(uri);
      if (!opened && mounted) setState(() => _notice = l10n.cbzOpenFolderFailed);
    } catch (_) {
      if (!mounted) return;
      setState(() => _notice = l10n.cbzOpenFolderFailed);
    }
  }

  static String _formatNumber(double value) => value == value.roundToDouble()
      ? value.toInt().toString()
      : value.toString();
}
