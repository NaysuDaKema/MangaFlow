import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/features/reader/reader_controller.dart';
import 'package:mangaflow/features/reader/reader_settings_sheet.dart';
import 'package:mangaflow/features/reader/widgets/paged_reader.dart';
import 'package:mangaflow/features/reader/widgets/reader_overlay.dart';
import 'package:mangaflow/features/reader/widgets/webtoon_reader.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:window_manager/window_manager.dart';

/// Full-screen chapter reader. No app bar, black background, controls live in
/// [ReaderOverlay] and are toggled by a single tap.
class ReaderScreen extends ConsumerStatefulWidget {
  const ReaderScreen({super.key, required this.chapterId, this.title});

  final String chapterId;
  final TitleCard? title;

  @override
  ConsumerState<ReaderScreen> createState() => _ReaderScreenState();
}

class _ReaderScreenState extends ConsumerState<ReaderScreen> {
  final ScrollController _webtoonScroll = ScrollController();
  ReaderController? _controller;

  ReaderArgs get _args =>
      ReaderArgs(chapterId: widget.chapterId, title: widget.title);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) {
        return;
      }
      // `.notifier` даёт сам ReaderController; без него вернулся бы ReaderState.
      final controller = ref.read(readerControllerProvider(_args).notifier);
      _controller = controller;
      unawaited(controller.load());
    });
  }

  @override
  void dispose() {
    // Page changes already persist progress; this only covers leaving the
    // reader without having changed page.
    _controller?.saveProgress();
    _webtoonScroll.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final controller = ref.watch(readerControllerProvider(_args).notifier);
    _controller = controller;
    final state = ref.watch(readerControllerProvider(_args));
    final l10n = AppLocalizations.of(context);

    ref.listen<int>(
      readerControllerProvider(_args).select((s) => s.currentIndex),
      (previous, next) {
        if (previous == next) {
          return;
        }
        _maybeAutoTranslate();
      },
    );
    ref.listen<int>(
      readerControllerProvider(_args).select((s) => s.pages.length),
      (previous, next) {
        if (previous == next || next == 0) {
          return;
        }
        _maybeAutoTranslate();
      },
    );
    // Per-title reader settings become addressable only once the chapter — and
    // therefore the real title id — is known (brief §7).
    ref.listen<String?>(
      readerControllerProvider(_args).select((s) => s.chapter?.titleId),
      (previous, next) {
        if (next == null || next.isEmpty || next == previous) {
          return;
        }
        unawaited(_applySeriesSettings(next));
      },
    );
    // A cold start (the free Render instance sleeping) announces itself with a
    // SnackBar: the reader is a full-screen black surface, so a dedicated
    // warm-up panel would hide the pages, and the retry button of the ErrorView
    // below is already the way out.
    ref.listen<ApiErrorKind?>(
      readerControllerProvider(_args).select((s) => s.errorKind),
      (previous, next) {
        if (next == null || next == previous) {
          return;
        }
        if (!ref.read(serverWarmupProvider).presentsAsWarming(next)) {
          return;
        }
        ScaffoldMessenger.maybeOf(context)?.showSnackBar(
          SnackBar(
            content: Text(l10n.serverWarmingBody),
            duration: const Duration(seconds: 6),
          ),
        );
      },
    );

    final bindings = <ShortcutActivator, VoidCallback>{
      const SingleActivator(LogicalKeyboardKey.arrowRight): controller.nextPage,
      const SingleActivator(LogicalKeyboardKey.space): controller.nextPage,
      const SingleActivator(LogicalKeyboardKey.arrowLeft):
          controller.previousPage,
      const SingleActivator(LogicalKeyboardKey.arrowUp): () => _scrollBy(-320),
      const SingleActivator(LogicalKeyboardKey.arrowDown): () => _scrollBy(320),
      const SingleActivator(LogicalKeyboardKey.escape): () =>
          Navigator.of(context).maybePop(),
      const SingleActivator(LogicalKeyboardKey.keyT): () =>
          unawaited(controller.translateCurrentPage()),
      const SingleActivator(LogicalKeyboardKey.keyF): () =>
          unawaited(_toggleFullscreen()),
    };

    final String chapterKey = state.chapter?.id ?? widget.chapterId;
    final Widget body = state.mode == ReaderMode.webtoon
        ? WebtoonReader(
            key: ValueKey<String>('webtoon:$chapterKey'),
            controller: controller,
            state: state,
            scrollController: _webtoonScroll,
          )
        : PagedReader(
            key: ValueKey<String>('paged:$chapterKey'),
            controller: controller,
            state: state,
          );

    return Scaffold(
      backgroundColor: Colors.black,
      extendBody: true,
      body: CallbackShortcuts(
        bindings: bindings,
        child: Focus(
          autofocus: true,
          child: Stack(
            fit: StackFit.expand,
            children: <Widget>[
              GestureDetector(
                behavior: HitTestBehavior.opaque,
                onTap: controller.toggleOverlay,
                child: body,
              ),
              // Per-title brightness: a black scrim on top of the pages. Kept
              // non-interactive so it never eats a tap meant for the reader.
              if (state.brightness < 0.995)
                IgnorePointer(
                  child: ColoredBox(
                    color: Colors.black.withOpacity(
                      (1 - state.brightness).clamp(0.0, 0.8),
                    ),
                  ),
                ),
              if (state.isLoading)
                const ColoredBox(
                  color: Colors.black,
                  child: Center(
                    child: CircularProgressIndicator(color: AppColors.accent),
                  ),
                ),
              if (!state.isLoading && !state.hasPages && state.error != null)
                ErrorView(
                  message: _errorText(l10n, state.error),
                  onRetry: () => unawaited(controller.retry()),
                  retryLabel: l10n.actionRetry,
                ),
              if (!state.isLoading && !state.hasPages && state.error == null)
                EmptyView(
                  title: l10n.readerNoPages,
                  icon: Icons.menu_book_outlined,
                ),
              Positioned.fill(
                child: ReaderOverlay(
                  controller: controller,
                  state: state,
                  onOpenSettings: () => unawaited(_openSettings()),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  /// Loads (cache first, then backend) and applies the per-title settings.
  Future<void> _applySeriesSettings(String titleId) async {
    final controller = _controller;
    if (controller == null) return;
    final settings = await ref.read(perSeriesRepositoryProvider).load(titleId);
    if (!mounted || _controller != controller) return;
    controller.setSeriesSettings(
      settings,
      defaultRtl: defaultRtlForContentType(
        widget.title?.type ?? '',
      ),
    );
  }

  Future<void> _openSettings() async {
    final controller = _controller;
    if (controller == null) return;
    final titleId =
        controller.readerState.chapter?.titleId ?? widget.title?.id ?? '';
    if (titleId.isEmpty) return;
    final saved = await showReaderSettingsSheet(
      context,
      titleId: titleId,
      titleName: widget.title?.title ??
          controller.readerState.chapter?.displayName ??
          '',
      defaultRightToLeft: defaultRtlForContentType(widget.title?.type ?? ''),
    );
    if (saved == null || !mounted) return;
    controller.setSeriesSettings(
      saved,
      defaultRtl: defaultRtlForContentType(widget.title?.type ?? ''),
    );
  }

  void _maybeAutoTranslate() {
    final controller = _controller;
    if (controller == null) {
      return;
    }
    if (!ref.read(settingsStoreProvider).settings.autoTranslate) {
      return;
    }
    unawaited(controller.translateCurrentPage());
  }

  String _errorText(AppLocalizations l10n, String? error) {
    if (error == null) {
      return '';
    }
    return error == readerUnknownError ? l10n.errorUnknown : error;
  }

  void _scrollBy(double delta) {
    if (!_webtoonScroll.hasClients) {
      return;
    }
    final target = (_webtoonScroll.offset + delta)
        .clamp(0.0, _webtoonScroll.position.maxScrollExtent)
        .toDouble();
    unawaited(
      _webtoonScroll.animateTo(
        target,
        duration: const Duration(milliseconds: 180),
        curve: Curves.easeOut,
      ),
    );
  }

  Future<void> _toggleFullscreen() async {
    if (!AppConfig.isDesktop) {
      return;
    }
    try {
      final isFullscreen = await windowManager.isFullScreen();
      await windowManager.setFullScreen(!isFullscreen);
    } catch (_) {
      // window_manager is best effort; a failure must never break reading.
    }
  }
}
