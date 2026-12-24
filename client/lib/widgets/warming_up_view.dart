import 'dart:async';

import 'package:flutter/material.dart';
import 'package:mangaflow/core/theme/app_colors.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// Full-screen «сервер просыпается» state.
///
/// The backend is deployed to Render Free, which sleeps after 15 minutes of
/// inactivity: the first request then needs 10–30 seconds. That wait is a normal
/// state of the deployment, so it must never look like [ErrorView] — hence a
/// determinate progress bar over the 30-second window and a button that retries
/// immediately instead of making the user wait for the timer.
class WarmingUpView extends StatelessWidget {
  const WarmingUpView({super.key, this.onRetry, this.retryLabel});

  final VoidCallback? onRetry;

  /// Overrides the default «Повторить сейчас» label.
  final String? retryLabel;

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    final theme = Theme.of(context);

    return Center(
      child: Padding(
        padding: const EdgeInsets.all(32),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            const Icon(
              Icons.cloud_sync_outlined,
              size: 56,
              color: AppColors.accent,
            ),
            const SizedBox(height: 16),
            Text(
              l10n.serverWarmingTitle,
              textAlign: TextAlign.center,
              style: theme.textTheme.titleMedium,
            ),
            const SizedBox(height: 8),
            Text(
              l10n.serverWarmingBody,
              textAlign: TextAlign.center,
              style: theme.textTheme.bodyMedium
                  ?.copyWith(color: AppColors.textMuted),
            ),
            const SizedBox(height: 20),
            const SizedBox(width: 240, child: WarmUpProgress()),
            if (onRetry != null) ...[
              const SizedBox(height: 16),
              FilledButton.icon(
                onPressed: onRetry,
                icon: const Icon(Icons.refresh),
                label: Text(retryLabel ?? l10n.serverWarmingRetryNow),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

/// Inline variant for screens that keep showing offline content meanwhile
/// (the library renders from the local store).
class WarmingUpBanner extends StatelessWidget {
  const WarmingUpBanner({super.key, this.onRetry});

  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    final theme = Theme.of(context);

    return Material(
      color: AppColors.accent.withOpacity(0.12),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 10, 8, 10),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: <Widget>[
            const SizedBox(
              width: 18,
              height: 18,
              child: CircularProgressIndicator(
                strokeWidth: 2,
                color: AppColors.accent,
              ),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Text(l10n.serverWarmingTitle, style: theme.textTheme.labelLarge),
                  Text(
                    l10n.serverWarmingBody,
                    style: theme.textTheme.bodySmall
                        ?.copyWith(color: AppColors.textMuted),
                  ),
                ],
              ),
            ),
            if (onRetry != null)
              TextButton(
                onPressed: onRetry,
                child: Text(l10n.serverWarmingRetryNow),
              ),
          ],
        ),
      ),
    );
  }
}

/// Determinate progress over the documented 30-second wake-up window.
///
/// It is cosmetic: the scale never reaches 100 % (the request is retried by the
/// user or by the screen), and it keeps running past 30 s so a longer cold start
/// does not look stalled at "30 s".
class WarmUpProgress extends StatefulWidget {
  const WarmUpProgress({super.key});

  @override
  State<WarmUpProgress> createState() => _WarmUpProgressState();
}

class _WarmUpProgressState extends State<WarmUpProgress> {
  /// Documented worst case for the first answer after a Render Free sleep.
  static const int _windowSeconds = 30;

  Timer? _ticker;
  int _elapsedSeconds = 0;

  @override
  void initState() {
    super.initState();
    _ticker = Timer.periodic(const Duration(seconds: 1), (Timer timer) {
      if (!mounted) return;
      setState(() => _elapsedSeconds++);
    });
  }

  @override
  void dispose() {
    _ticker?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    final filled = _elapsedSeconds < _windowSeconds
        ? _elapsedSeconds
        : _windowSeconds;
    final progress = (filled / _windowSeconds).clamp(0.05, 0.98).toDouble();

    return Column(
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        ClipRRect(
          borderRadius: BorderRadius.circular(4),
          child: LinearProgressIndicator(
            value: progress,
            minHeight: 6,
            backgroundColor: AppColors.textMuted.withOpacity(0.25),
            valueColor: const AlwaysStoppedAnimation<Color>(AppColors.accent),
          ),
        ),
        const SizedBox(height: 6),
        Text(
          l10n.serverWarmingElapsed(_elapsedSeconds),
          style: Theme.of(context)
              .textTheme
              .bodySmall
              ?.copyWith(color: AppColors.textMuted),
        ),
      ],
    );
  }
}
