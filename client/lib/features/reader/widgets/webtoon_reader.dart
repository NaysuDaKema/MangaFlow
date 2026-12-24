import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/features/reader/reader_controller.dart';
import 'package:mangaflow/features/reader/widgets/isolated_page_image.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/error_view.dart';

/// Continuous vertical reader for manhwa/manhua: full-width images, no gaps.
class WebtoonReader extends ConsumerStatefulWidget {
  const WebtoonReader({
    super.key,
    required this.controller,
    required this.state,
    this.scrollController,
  });

  final ReaderController controller;
  final ReaderState state;

  /// Owned by the reader screen so desktop keys can scroll the strip.
  final ScrollController? scrollController;

  @override
  ConsumerState<WebtoonReader> createState() => _WebtoonReaderState();
}

class _WebtoonReaderState extends ConsumerState<WebtoonReader> {
  final List<GlobalKey> _keys = <GlobalKey>[];
  ScrollController? _ownController;
  int _currentIndex = 0;
  double _lastOffset = 0;

  ScrollController? get _effective =>
      widget.scrollController ?? _ownController;

  @override
  void initState() {
    super.initState();
    _currentIndex = widget.state.currentIndex;
    _syncKeys(widget.state.pages.length);
    final provided = widget.scrollController;
    if (provided != null) {
      provided.addListener(_onScroll);
    } else {
      _ownController = ScrollController()..addListener(_onScroll);
    }
  }

  @override
  void didUpdateWidget(covariant WebtoonReader oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.scrollController != oldWidget.scrollController) {
      oldWidget.scrollController?.removeListener(_onScroll);
      final provided = widget.scrollController;
      if (provided != null) {
        provided.addListener(_onScroll);
      }
    }
    final length = widget.state.pages.length;
    _syncKeys(length);
    if (length != oldWidget.state.pages.length) {
      _currentIndex = widget.state.currentIndex;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) {
          return;
        }
        _scrollToIndex(widget.state.currentIndex);
        _precacheAround(widget.state.currentIndex);
      });
      return;
    }
    if (widget.state.currentIndex != oldWidget.state.currentIndex) {
      final target = widget.state.currentIndex;
      _currentIndex = target;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) {
          return;
        }
        _scrollToIndex(target);
      });
    }
  }

  @override
  void dispose() {
    final own = _ownController;
    if (own != null) {
      own.removeListener(_onScroll);
      own.dispose();
    }
    widget.scrollController?.removeListener(_onScroll);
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
    return ListView.builder(
      controller: _effective,
      padding: EdgeInsets.zero,
      itemCount: total,
      itemBuilder: (context, index) => _WebtoonPage(
        key: index < _keys.length ? _keys[index] : null,
        page: state.pages[index],
        pageLabel: l10n.readerPage(index + 1, total),
        onRetry: () => _retryTranslation(index),
      ),
    );
  }

  void _syncKeys(int count) {
    while (_keys.length < count) {
      _keys.add(GlobalKey());
    }
    while (_keys.length > count) {
      _keys.removeLast();
    }
  }

  void _onScroll() {
    final controller = _effective;
    if (controller == null || !controller.hasClients) {
      return;
    }
    final offset = controller.offset;
    if ((offset - _lastOffset).abs() < 32) {
      return;
    }
    _lastOffset = offset;
    final index = _visibleIndex();
    if (index == _currentIndex) {
      return;
    }
    _currentIndex = index;
    widget.controller.goToPage(index);
    _precacheAround(index);
  }

  /// First page whose top edge has scrolled past the viewport top.
  int _visibleIndex() {
    var result = _currentIndex;
    for (var i = 0; i < _keys.length; i++) {
      final itemContext = _keys[i].currentContext;
      if (itemContext == null) {
        continue;
      }
      final box = itemContext.findRenderObject();
      if (box is! RenderBox || !box.hasSize) {
        continue;
      }
      final dy = box.localToGlobal(Offset.zero).dy;
      if (dy <= 1) {
        result = i;
      } else {
        break;
      }
    }
    return result;
  }

  void _scrollToIndex(int index) {
    final controller = _effective;
    if (controller == null || !controller.hasClients) {
      return;
    }
    if (index < 0 || index >= widget.state.pages.length) {
      return;
    }
    final itemContext = _keys[index].currentContext;
    if (itemContext != null) {
      unawaited(
        Scrollable.ensureVisible(
          itemContext,
          duration: const Duration(milliseconds: 220),
          curve: Curves.easeOut,
        ),
      );
      return;
    }
    final max = controller.position.maxScrollExtent;
    final last = widget.state.pages.length - 1;
    final ratio = last <= 0 ? 0.0 : index / last;
    unawaited(
      controller.animateTo(
        max * ratio,
        duration: const Duration(milliseconds: 220),
        curve: Curves.easeOut,
      ),
    );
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

/// One full-width strip image with an inline retry on failure.
///
/// The strip reserves the page's own aspect ratio **before** the pixels arrive,
/// which is what keeps a long webtoon from re-flowing (and the scroll position
/// from jumping) as pages decode — the actual fix for "лента дёргается"
/// (brief §8). The dimensions come from the chapter payload; when the backend
/// omits them the placeholder height is used and one reflow is possible.
class _WebtoonPage extends StatelessWidget {
  const _WebtoonPage({
    super.key,
    required this.page,
    required this.pageLabel,
    required this.onRetry,
  });

  final ReaderPageState page;

  /// TalkBack label, e.g. "Страница 3 из 24" (D-15).
  final String pageLabel;

  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    if (page.error != null) {
      return SizedBox(
        height: 320,
        child: ErrorView(
          message: page.error == readerUnknownError
              ? l10n.errorUnknown
              : page.error!,
          icon: Icons.error_outline,
          onRetry: onRetry,
          retryLabel: l10n.actionRetry,
        ),
      );
    }

    final width = page.page.width;
    final height = page.page.height;
    final hasRatio = width != null && height != null && width > 0 && height > 0;
    final ratio = hasRatio ? width / height : 0.62;

    final decodeWidth = (MediaQuery.sizeOf(context).width *
            MediaQuery.devicePixelRatioOf(context))
        .round()
        .clamp(320, 2400);

    return AspectRatio(
      aspectRatio: ratio,
      child: ReaderPageImage(
        page: page,
        fit: BoxFit.fitWidth,
        semanticLabel: pageLabel,
        decodeWidth: decodeWidth,
        onRetry: onRetry,
      ),
    );
  }
}
