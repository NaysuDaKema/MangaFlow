import 'package:cached_network_image/cached_network_image.dart';
import 'package:flutter/material.dart';

import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/widgets/shimmer.dart';

/// Обложка тайтла с плейсхолдером-скелетом и заглушкой при ошибке загрузки.
///
/// Всегда сохраняет пропорцию обложки 2:3 ([AppColors.coverAspectRatio]) и
/// скругляет углы, чтобы сетка каталога выглядела ровно.
class CoverImage extends StatelessWidget {
  const CoverImage({
    super.key,
    required this.url,
    this.width,
    this.height,
    this.radius = AppColors.cardRadius,
    this.fit = BoxFit.cover,
  });

  /// Абсолютный URL изображения. `null` и пустая строка дают заглушку.
  final String? url;

  final double? width;
  final double? height;
  final double radius;
  final BoxFit fit;

  @override
  Widget build(BuildContext context) {
    final target = url;
    final hasUrl = target != null && target.trim().isNotEmpty;

    Widget image;
    if (!hasUrl) {
      image = const _CoverPlaceholder();
    } else {
      image = CachedNetworkImage(
        imageUrl: target,
        fit: fit,
        width: width,
        height: height,
        fadeInDuration: const Duration(milliseconds: 180),
        placeholder: (context, _) => const Shimmer(child: SkeletonBox(radius: 0)),
        errorWidget: (context, _, __) => const _CoverPlaceholder(isBroken: true),
      );
    }

    final rounded = ClipRRect(
      borderRadius: BorderRadius.circular(radius),
      child: image,
    );

    if (width != null && height != null) {
      return SizedBox(width: width, height: height, child: rounded);
    }
    return AspectRatio(
      aspectRatio: AppColors.coverAspectRatio,
      child: rounded,
    );
  }
}

class _CoverPlaceholder extends StatelessWidget {
  const _CoverPlaceholder({this.isBroken = false});

  final bool isBroken;

  @override
  Widget build(BuildContext context) {
    return ColoredBox(
      color: AppColors.surfaceAlt,
      child: Center(
        child: Icon(
          isBroken ? Icons.broken_image_outlined : Icons.menu_book_outlined,
          color: AppColors.textMuted,
          size: 28,
        ),
      ),
    );
  }
}
