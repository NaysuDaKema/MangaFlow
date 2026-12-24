import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/core/utils/formatters.dart';
import 'package:mangaflow/features/reader/reader_controller.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Reader chrome: top bar (back, chapter name, page counter) and bottom bar
/// (page slider, jump field, translation controls). Hidden by a single tap.
///
/// Accessibility (D-15): the chapter title is marked as a header and the page
/// counter as a live region, so TalkBack announces both "глава" and "страница"
/// as they change; every icon button carries a tooltip and a 48 dp target.
class ReaderOverlay extends ConsumerWidget {
  const ReaderOverlay({
    super.key,
    required this.controller,
    required this.state,
    this.onOpenSettings,
  });

  final ReaderController controller;
  final ReaderState state;

  /// Opens the per-title reader settings sheet (brief §7).
  final VoidCallback? onOpenSettings;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final l10n = AppLocalizations.of(context);
    final visible = state.overlayVisible;
    return IgnorePointer(
      ignoring: !visible,
      child: AnimatedOpacity(
        opacity: visible ? 1 : 0,
        duration: const Duration(milliseconds: 180),
        curve: Curves.easeOut,
        child: AnimatedSlide(
          offset: visible ? Offset.zero : const Offset(0, -0.03),
          duration: const Duration(milliseconds: 180),
          curve: Curves.easeOut,
          child: Column(
            children: <Widget>[
              _topBar(context, l10n),
              const Spacer(),
              _bottomBar(context, l10n),
            ],
          ),
        ),
      ),
    );
  }

  Widget _topBar(BuildContext context, AppLocalizations l10n) {
    final page = state.currentPage;
    return DecoratedBox(
      decoration: const BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.topCenter,
          end: Alignment.bottomCenter,
          colors: <Color>[Color(0xE6000000), Color(0x00000000)],
        ),
      ),
      child: SafeArea(
        bottom: false,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Row(
              children: <Widget>[
                IconButton(
                  icon: const Icon(Icons.arrow_back),
                  color: Colors.white,
                  tooltip: l10n.actionClose,
                  onPressed: () => Navigator.of(context).maybePop(),
                ),
                Expanded(
                  child: Semantics(
                    header: true,
                    label: state.chapter?.displayName ?? l10n.readerChapter,
                    child: ExcludeSemantics(
                      child: Text(
                        state.chapter?.displayName ?? l10n.readerChapter,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          color: Colors.white,
                          fontSize: 15,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                  ),
                ),
                if (onOpenSettings != null)
                  ConstrainedBox(
                    constraints:
                        const BoxConstraints(minWidth: 48, minHeight: 48),
                    child: IconButton(
                      icon: const Icon(Icons.tune, size: 20),
                      color: Colors.white,
                      tooltip: l10n.readerSettingsTitle,
                      onPressed: onOpenSettings,
                    ),
                  ),
                Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 12),
                  child: Semantics(
                    // Live region: the page number is announced as it changes.
                    liveRegion: true,
                    label: l10n.readerPage(
                      state.currentPageNumber,
                      state.pageCount,
                    ),
                    child: ExcludeSemantics(
                      child: Text(
                        l10n.readerPage(
                          state.currentPageNumber,
                          state.pageCount,
                        ),
                        style: const TextStyle(
                          color: AppColors.textMuted,
                          fontSize: 13,
                        ),
                      ),
                    ),
                  ),
                ),
              ],
            ),
            if (state.isTranslating) ...<Widget>[
              const LinearProgressIndicator(
                minHeight: 2,
                color: AppColors.accent,
                backgroundColor: Colors.transparent,
              ),
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Text(
                  l10n.readerTranslating,
                  style: const TextStyle(
                    color: AppColors.textMuted,
                    fontSize: 11,
                  ),
                ),
              ),
            ],
            if (page?.error != null)
              Padding(
                padding: const EdgeInsets.fromLTRB(16, 4, 16, 0),
                child: Text(
                  page!.error == readerUnknownError
                      ? l10n.errorUnknown
                      : page.error!,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(color: AppColors.danger, fontSize: 12),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _bottomBar(BuildContext context, AppLocalizations l10n) {
    final total = state.pageCount;
    final maxPage = total > 1 ? (total - 1).toDouble() : 1.0;
    final value = total > 1
        ? state.currentIndex.toDouble().clamp(0.0, maxPage).toDouble()
        : 0.0;
    final page = state.currentPage;
    final showTranslation = page?.translated ?? false;

    return DecoratedBox(
      decoration: const BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.bottomCenter,
          end: Alignment.topCenter,
          colors: <Color>[Color(0xE6000000), Color(0x00000000)],
        ),
      ),
      child: SafeArea(
        top: false,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(12, 4, 12, 10),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              Row(
                children: <Widget>[
                  IconButton(
                    icon: const Icon(Icons.skip_previous),
                    color: Colors.white,
                    tooltip: l10n.readerPrevChapter,
                    onPressed: () => Navigator.of(context).maybePop(),
                  ),
                  Expanded(
                    child: Slider(
                      value: value,
                      min: 0,
                      max: maxPage,
                      activeColor: AppColors.accent,
                      inactiveColor: AppColors.divider,
                      onChanged: total > 1
                          ? (double next) => controller.goToPage(next.round())
                          : null,
                    ),
                  ),
                  IconButton(
                    icon: const Icon(Icons.skip_next),
                    color: Colors.white,
                    tooltip: l10n.readerNextChapter,
                    onPressed: () => Navigator.of(context).maybePop(),
                  ),
                ],
              ),
              Row(
                children: <Widget>[
                  SizedBox(
                    width: 64,
                    child: TextFormField(
                      key: ValueKey<int>(state.currentPageNumber),
                      initialValue: '${state.currentPageNumber}',
                      keyboardType: TextInputType.number,
                      textAlign: TextAlign.center,
                      inputFormatters: <TextInputFormatter>[
                        FilteringTextInputFormatter.digitsOnly,
                      ],
                      style: const TextStyle(color: Colors.white, fontSize: 13),
                      decoration: InputDecoration(
                        labelText: l10n.readerJumpToPage,
                        labelStyle: const TextStyle(
                          color: AppColors.textMuted,
                          fontSize: 11,
                        ),
                        isDense: true,
                      ),
                      onFieldSubmitted: (String raw) {
                        final parsed = int.tryParse(raw.trim());
                        if (parsed != null) {
                          controller.goToPage(parsed - 1);
                        }
                      },
                    ),
                  ),
                  const Spacer(),
                  Text(
                    l10n.readerProgress(
                      Formatters.progressPercent(state.progress),
                    ),
                    style: const TextStyle(
                      color: AppColors.textMuted,
                      fontSize: 12,
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 10),
              Row(
                children: <Widget>[
                  SegmentedButton<bool>(
                    showSelectedIcon: false,
                    style: const ButtonStyle(
                      visualDensity: VisualDensity.compact,
                    ),
                    segments: <ButtonSegment<bool>>[
                      ButtonSegment<bool>(
                        value: false,
                        icon: const Icon(Icons.image_outlined, size: 16),
                        label: Text(l10n.readerShowOriginal),
                      ),
                      ButtonSegment<bool>(
                        value: true,
                        icon: const Icon(Icons.translate, size: 16),
                        label: Text(l10n.readerShowTranslation),
                      ),
                    ],
                    selected: <bool>{showTranslation},
                    onSelectionChanged: (Set<bool> selection) {
                      if (selection.isEmpty) {
                        return;
                      }
                      final index = state.currentIndex;
                      final current = state.currentPage;
                      if (current == null) {
                        return;
                      }
                      if (current.translated == selection.first) {
                        return;
                      }
                      unawaited(controller.toggleTranslation(index));
                    },
                  ),
                  const Spacer(),
                  FilledButton.icon(
                    onPressed: (page == null || page.isLoading)
                        ? null
                        : () => unawaited(
                            controller.translateCurrentPage(force: true),
                          ),
                    style: FilledButton.styleFrom(
                      backgroundColor: AppColors.accent,
                      foregroundColor: Colors.black,
                      visualDensity: VisualDensity.compact,
                    ),
                    icon: page?.isLoading == true
                        ? const SizedBox(
                            width: 14,
                            height: 14,
                            child: CircularProgressIndicator(
                              strokeWidth: 2,
                              color: Colors.black,
                            ),
                          )
                        : const Icon(Icons.translate, size: 18),
                    label: Text(l10n.readerTranslate),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
