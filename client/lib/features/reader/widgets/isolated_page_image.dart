import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/core/utils/image_pipeline.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/features/reader/reader_controller.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/shimmer.dart';

/// Maps the user's per-title fit mode onto a Flutter [BoxFit].
BoxFit boxFitForReaderFit(ReaderFit fit) {
  switch (fit) {
    case ReaderFit.contain:
      return BoxFit.contain;
    case ReaderFit.cover:
      return BoxFit.cover;
    case ReaderFit.width:
      return BoxFit.fitWidth;
    case ReaderFit.height:
      return BoxFit.fitHeight;
    case ReaderFit.original:
      return BoxFit.none;
  }
}

/// One reader page, decoded and downscaled **off the UI thread**.
///
/// Why this exists: a vertical webtoon of 2000×3000 pages makes the engine
/// decode megabytes per frame on the raster thread, which is what makes the feed
/// stutter on a mid-range phone. The heavy work is moved into `Isolate.run` by
/// [decodeAndResizeInIsolate], and the result goes into a byte-bounded LRU
/// ([PageImageCache]) so scrubbing back and forth never re-decodes.
///
/// Pages that are already viewport-sized pass through untouched: re-encoding
/// them would cost CPU and quality for nothing (see [planImageWork]).
class IsolatedPageImage extends ConsumerStatefulWidget {
  const IsolatedPageImage({
    super.key,
    required this.cacheKey,
    required this.fit,
    this.localPath,
    this.url,
    this.fallbackUrl,
    this.decodeWidth = 1440,
    this.semanticLabel,
    this.onRetry,
  });

  /// Identity in the cache: the local path or the absolute url.
  final String cacheKey;

  /// Absolute path of a downloaded page; wins over [url] when present.
  final String? localPath;

  /// Network url (already absolute) for a page that is not downloaded.
  final String? url;

  /// Ссылка на ОРИГИНАЛ страницы — используется, если [url] не загрузился.
  ///
  /// Переводчик живёт на бесплатном тарифе Render и засыпает, а
  /// `/api/v1/translate/{page_hash}` в этот момент отвечает `503`
  /// (`TranslatorUnavailableError`). Перевод — необязательная функция, поэтому
  /// вместо фатальной ошибки показываем оригинал страницы и честно помечаем
  /// подмену (см. [_fellBack]), а не оставляем читателя без картинки.
  final String? fallbackUrl;

  final BoxFit fit;

  /// Widest decode target in physical pixels.
  final int decodeWidth;

  /// TalkBack label, e.g. "Страница 3 из 24".
  final String? semanticLabel;

  final VoidCallback? onRetry;

  @override
  ConsumerState<IsolatedPageImage> createState() => _IsolatedPageImageState();
}

class _IsolatedPageImageState extends ConsumerState<IsolatedPageImage> {
  Uint8List? _bytes;
  bool _loading = true;
  String? _error;

  /// Показан оригинал вместо перевода: картинка перевода не загрузилась.
  bool _fellBack = false;

  /// Guards against an out-of-order resolve overwriting a newer one.
  int _generation = 0;

  @override
  void initState() {
    super.initState();
    unawaited(_resolve());
  }

  @override
  void didUpdateWidget(covariant IsolatedPageImage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.cacheKey != widget.cacheKey ||
        oldWidget.localPath != widget.localPath ||
        oldWidget.url != widget.url ||
        oldWidget.decodeWidth != widget.decodeWidth) {
      _fellBack = false;
      unawaited(_resolve());
    }
  }

  /// URL, который читаем сейчас: оригинал, если уже откатились.
  String? get _effectiveUrl => _fellBack ? widget.fallbackUrl : widget.url;

  /// Откат кладём в кэш отдельным ключом, иначе оригинал затёр бы перевод.
  String get _effectiveCacheKey =>
      _fellBack ? '${widget.cacheKey}|original' : widget.cacheKey;

  Future<void> _resolve() async {
    final generation = ++_generation;
    final cache = ref.read(pageImageCacheProvider);

    final cached = cache.get(_effectiveCacheKey);
    if (cached != null) {
      setState(() {
        _bytes = cached;
        _loading = false;
        _error = null;
      });
      return;
    }

    setState(() {
      _loading = true;
      _error = null;
    });

    try {
      final raw = await _readBytes();
      if (raw == null || raw.isEmpty) {
        throw const _PageImageException('empty payload');
      }
      // Heavy part: header probe + decode + resize + re-encode, in an isolate.
      final processed =
          await decodeAndResizeInIsolate(raw, maxWidth: widget.decodeWidth);
      final bytes = processed ?? raw;
      cache.put(_effectiveCacheKey, bytes);
      if (!mounted || generation != _generation) return;
      setState(() {
        _bytes = bytes;
        _loading = false;
      });
    } catch (error) {
      if (!mounted || generation != _generation) return;
      // Перевод не отдался — один раз пробуем оригинал и только потом ругаемся.
      final fallback = widget.fallbackUrl;
      if (!_fellBack &&
          fallback != null &&
          fallback.isNotEmpty &&
          fallback != widget.url) {
        _fellBack = true;
        await _resolve();
        return;
      }
      setState(() {
        _loading = false;
        _error = '$error';
      });
    }
  }

  Future<Uint8List?> _readBytes() async {
    final path = widget.localPath;
    if (path != null && path.isNotEmpty) {
      final file = File(path);
      if (await file.exists()) return file.readAsBytes();
    }
    final url = _effectiveUrl;
    if (url == null || url.isEmpty) return null;
    final api = ref.read(apiClientProvider);
    return api.getBytes(api.absoluteUrl(url));
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    final bytes = _bytes;

    Widget child;
    if (bytes != null) {
      child = Image.memory(
        bytes,
        fit: widget.fit,
        gaplessPlayback: true,
        filterQuality: FilterQuality.medium,
        errorBuilder: (context, error, stackTrace) => _errorView(l10n),
      );
    } else if (_error != null) {
      child = _errorView(l10n);
    } else if (_loading) {
      child = const Center(child: SkeletonBox(width: 240, height: 320));
    } else {
      child = _errorView(l10n);
    }

    if (_fellBack && bytes != null) {
      // Подмена не должна быть молчаливой: читатель просил перевод, а видит
      // оригинал, и обязан понимать почему.
      child = Stack(
        fit: StackFit.expand,
        children: <Widget>[
          child,
          Positioned(
            left: 0,
            right: 0,
            top: 0,
            child: IgnorePointer(
              child: ColoredBox(
                color: AppColors.bg.withOpacity(0.82),
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
                  child: Text(
                    l10n.readerTranslateFailed,
                    textAlign: TextAlign.center,
                    style: const TextStyle(color: AppColors.danger, fontSize: 12),
                  ),
                ),
              ),
            ),
          ),
        ],
      );
    }

    // The page number and chapter are announced together so TalkBack reads
    // something meaningful instead of "image".
    final label = widget.semanticLabel;
    if (label == null || label.isEmpty) return child;
    return Semantics(
      image: true,
      label: label,
      container: true,
      child: ExcludeSemantics(child: child),
    );
  }

  Widget _errorView(AppLocalizations l10n) {
    return ErrorView(
      message: l10n.labelError,
      icon: Icons.broken_image_outlined,
      onRetry: widget.onRetry ?? () => unawaited(_resolve()),
      retryLabel: l10n.actionRetry,
    );
  }
}

/// Convenience: builds the correct [IsolatedPageImage] for a [ReaderPageState].
class ReaderPageImage extends ConsumerWidget {
  const ReaderPageImage({
    super.key,
    required this.page,
    required this.fit,
    required this.semanticLabel,
    this.decodeWidth = 1440,
    this.onRetry,
  });

  final ReaderPageState page;
  final BoxFit fit;
  final String semanticLabel;
  final int decodeWidth;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final local = page.localPath;
    if (local != null && local.isNotEmpty) {
      return IsolatedPageImage(
        cacheKey: local,
        localPath: local,
        fit: fit,
        decodeWidth: decodeWidth,
        semanticLabel: semanticLabel,
        onRetry: onRetry,
      );
    }

    final variant = page.translated && page.hasTranslation
        ? page.page.translationUrl
        : page.originalUrl;
    final url = variant == null || variant.isEmpty
        ? null
        : ref.read(apiClientProvider).absoluteUrl(variant);

    // Показываем перевод, но держим наготове оригинал: воркер перевода спит на
    // бесплатном тарифе и отвечает 503, а страница обязана остаться читаемой.
    final original = page.originalUrl;
    final fallback = page.translated && page.hasTranslation && original != null
        ? ref.read(apiClientProvider).absoluteUrl(original)
        : null;

    if (url == null) {
      return ColoredBox(
        color: AppColors.bg,
        child: Center(
          child: Icon(
            Icons.broken_image_outlined,
            color: AppColors.danger,
            size: 48,
          ),
        ),
      );
    }

    return IsolatedPageImage(
      cacheKey: url,
      url: url,
      fallbackUrl: fallback,
      fit: fit,
      decodeWidth: decodeWidth,
      semanticLabel: semanticLabel,
      onRetry: onRetry,
    );
  }
}

/// Internal marker so a failed payload is distinguishable from a network error.
class _PageImageException implements Exception {
  const _PageImageException(this.message);

  final String message;

  @override
  String toString() => '_PageImageException($message)';
}
