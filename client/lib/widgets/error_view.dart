import 'package:flutter/material.dart';

import 'package:mangaflow/core/theme/app_colors.dart';

/// Ошибка загрузки с кнопкой «Повторить».
///
/// Никогда не показывает сырой стек: [message] — уже человекочитаемая строка
/// (обычно `ApiException.message`).
class ErrorView extends StatelessWidget {
  const ErrorView({
    super.key,
    required this.message,
    this.onRetry,
    this.icon,
    this.retryLabel,
  });

  final String message;
  final VoidCallback? onRetry;
  final IconData? icon;
  final String? retryLabel;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);

    return Center(
      child: Padding(
        padding: const EdgeInsets.all(32),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              icon ?? Icons.cloud_off_outlined,
              size: 56,
              color: AppColors.danger,
            ),
            const SizedBox(height: 16),
            Text(
              message,
              textAlign: TextAlign.center,
              style: theme.textTheme.bodyLarge
                  ?.copyWith(color: AppColors.textMuted),
            ),
            if (onRetry != null) ...[
              const SizedBox(height: 20),
              FilledButton.icon(
                onPressed: onRetry,
                icon: const Icon(Icons.refresh),
                label: Text(retryLabel ?? 'Повторить'),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
