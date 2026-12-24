import 'package:flutter/material.dart';

import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/widgets/cover_image.dart';

/// Плитка тайтла для сеток и горизонтальных лент.
///
/// Показывает обложку 2:3, название в две строки и небольшие бейджи
/// (перевод, тип). Избранное отображается сердечком в углу.
class TitleCardTile extends StatelessWidget {
  const TitleCardTile({
    super.key,
    required this.title,
    required this.onTap,
    this.width = 140,
    this.baseUrl,
    this.showBadges = true,
  });

  final TitleCard title;
  final void Function(TitleCard title) onTap;
  final double width;

  /// Базовый адрес бэкенда — нужен, чтобы превратить `cover_proxy_url`
  /// в абсолютный адрес. `null` — используется `coverUrl` как есть.
  final String? baseUrl;

  final bool showBadges;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);

    return SizedBox(
      width: width,
      child: InkWell(
        onTap: () => onTap(title),
        borderRadius: BorderRadius.circular(AppColors.cardRadius),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: [
            Hero(
              tag: 'cover-${title.id}',
              child: Stack(
                children: [
                  CoverImage(url: title.coverFor(baseUrl ?? '')),
                  if (title.isFavorite)
                    const Positioned(
                      top: 6,
                      right: 6,
                      child: _RoundBadge(
                        icon: Icons.favorite,
                        color: AppColors.accent,
                      ),
                    ),
                  if (showBadges && title.translationStatus == 'full')
                    const Positioned(
                      bottom: 6,
                      left: 6,
                      child: _RoundBadge(
                        icon: Icons.translate,
                        color: AppColors.success,
                      ),
                    ),
                ],
              ),
            ),
            const SizedBox(height: 8),
            Text(
              title.title,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: theme.textTheme.bodyMedium?.copyWith(
                fontWeight: FontWeight.w600,
                color: AppColors.textPrimary,
                height: 1.25,
              ),
            ),
            const SizedBox(height: 2),
            Text(
              _subtitle(),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: theme.textTheme.bodySmall
                  ?.copyWith(color: AppColors.textMuted),
            ),
          ],
        ),
      ),
    );
  }

  String _subtitle() {
    final parts = <String>[];
    if (title.year != null) {
      parts.add('${title.year}');
    }
    if (title.chaptersCount != null) {
      parts.add('${title.chaptersCount} гл.');
    }
    if (parts.isEmpty) {
      return typeLabel(title.type);
    }
    return parts.join(' · ');
  }

  /// Локализованная подпись типа контента.
  static String typeLabel(String type) {
    switch (type) {
      case 'manhwa':
        return 'Манхва';
      case 'manhua':
        return 'Маньхуа';
      case 'manga':
        return 'Манга';
      default:
        return type;
    }
  }
}

class _RoundBadge extends StatelessWidget {
  const _RoundBadge({required this.icon, required this.color});

  final IconData icon;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(4),
      decoration: const BoxDecoration(
        color: Color(0xCC0F1115),
        shape: BoxShape.circle,
      ),
      child: Icon(icon, size: 14, color: color),
    );
  }
}
