import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/features/reader/reader_controller.dart';
import 'package:mangaflow/features/reader/widgets/isolated_page_image.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/error_view.dart';

/// Horizontal, one-image-per-page reader with pinch/double-tap zoom.
///
/// Images are decoded through [IsolatedPageImage] (isolate pipeline + bounded
/// cache) and honour the per-title fit mode (brief §7, §8).
class PagedReader extends ConsumerStatefulWidget {
  const PagedReader({super.key, required this.controller, required this.state});

  final ReaderController controller;
  final ReaderState state;

  @override
  ConsumerState<PagedReader> createState() => _PagedReaderState();
}

class _PagedReaderState extends ConsumerState<PagedReader> {
  late final PageController _pageController;

  @override
  void initState() {
    super.initState();
    final initial = widget.state.currentIndex;
    _pageController = PageController(initialPage: initial < 0 ? 0 : initial);
  }

  @override
  void didUpdateWidget(covariant PagedReader oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.state.pages.length != oldWidget.state.pages.length) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) {
          return;
        }
        _precacheAround(widget.state.currentIndex);
      });
    }
    final index = widget.state.currentIndex;
    if (index != oldWidget.state.currentIndex) {
      WidgetsBinding.instance.addPostFrameCallback((_) => _jumpTo(index));
    }
  }

  @override
  void dispose() {
    _pageController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final state = widget.state;
    if (state.pages.isEmpty) {
      return const SizedBox.shrink();
    }
    final l10n = AppLocalizations.of(context);
    final total = state.pages.length;
    return PageView.builder(
      controller: _pageController,
      // RTL flips the direction of the page order, which is what "справа налево"
      // means for a paged manga (brief §7).
      reverse: state.rtl,
      itemCount: total,
      onPageChanged: (index) {
        widget.controller.goToPage(index);
        _precacheAround(index);
      },
      itemBuilder: (context, index) => _PagedImage(
        key: ValueKey<int>(index),
        page: state.pages[index],
        pageLabel: l10n.readerPage(index + 1, total),
        fit: boxFitForReaderFit(state.fit),
        onRetry: () => _retryTranslation(index),
      ),
    );
  }

  void _jumpTo(int index) {
    if (!mounted || !_pageController.hasClients) {
      return;
    }
    final current = _pageController.page?.round();
    if (current == index) {
      return;
    }
    _pageController.jumpToPage(index);
  }

  void _retryTranslation(int index) {
    widget.controller.goToPage(index);
    unawaited(widget.controller.translateCurrentPage(force: true));
  }

  void _precacheAround(int index) {
    if (!mounted) {
      return;
    }
    final pages = widget.state.pages;
    final api = ref.read(apiClientProvider);
    final last = index + widget.state.preloadCount;
    for (var i = index; i <= last && i < pages.length; i++) {
      if (i < 0) {
        continue;
      }
      final url = pages[i].networkUrl;
      if (url == null || url.isEmpty) {
        continue;
      }
      final absolute = api.absoluteUrl(url);
      if (absolute.isEmpty) {
        continue;
      }
      unawaited(
        precacheImage(
          NetworkImage(absolute),
          context,
          onError: (Object error, StackTrace? stackTrace) {},
        ),
      );
    }
  }
}

/// A single page: zoomable, with an inline retry on failure.
class _PagedImage extends ConsumerStatefulWidget {
  const _PagedImage({
    super.key,
    required this.page,
    required this.pageLabel,
    required this.fit,
    required this.onRetry,
  });

  final ReaderPageState page;

  /// TalkBack label, e.g. "Страница 3 из 24" (D-15).
  final String pageLabel;

  final BoxFit fit;
  final VoidCallback onRetry;

  @override
  ConsumerState<_PagedImage> createState() => _PagedImageState();
}

class _PagedImageState extends ConsumerState<_PagedImage> {
  final TransformationController _zoom = TransformationController();
  bool _zoomed = false;

  @override
  void dispose() {
    _zoom.dispose();
    super.dispose();
  }

  void _toggleZoom() {
    setState(() {
      _zoomed = !_zoomed;
      _zoom.value = _zoomed
          ? Matrix4.diagonal3Values(2, 2, 1)
          : Matrix4.identity();
    });
  }

  @override
  Widget build(BuildContext context) {
    final page = widget.page;
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onDoubleTap: _toggleZoom,
      child: InteractiveViewer(
        transformationController: _zoom,
        minScale: 1,
        maxScale: 4,
        child: Center(child: _buildImage(context, page)),
      ),
    );
  }

  Widget _buildImage(BuildContext context, ReaderPageState page) {
    final l10n = AppLocalizations.of(context);
    if (page.error != null) {
      return ErrorView(
        message: page.error == readerUnknownError
            ? l10n.errorUnknown
            : page.error!,
        icon: Icons.error_outline,
        onRetry: widget.onRetry,
        retryLabel: l10n.actionRetry,
      );
    }
    final decodeWidth = (MediaQuery.sizeOf(context).width *
            MediaQuery.devicePixelRatioOf(context))
        .round()
        .clamp(320, 2400);
    return ReaderPageImage(
      page: page,
      fit: widget.fit,
      semanticLabel: widget.pageLabel,
      decodeWidth: decodeWidth,
      onRetry: widget.onRetry,
    );
  }
}
