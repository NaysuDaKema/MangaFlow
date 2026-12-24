import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/utils/formatters.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/cover_image.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/section_header.dart';
import 'package:mangaflow/widgets/shimmer.dart';
import 'package:mangaflow/widgets/title_card_tile.dart';
import 'package:mangaflow/widgets/warming_up_view.dart';

const double _historyRailHeight = 210;
const double _cardRailHeight = 250;

final _homeProvider = FutureProvider.autoDispose<HomeFeed>(
  (ref) => ref.watch(homeRepositoryProvider).home(),
);

class HomeScreen extends ConsumerWidget {
  const HomeScreen({super.key});

  /// Re-probes the backend and re-runs the feed.
  ///
  /// Used both by the error state and by the «сервер просыпается» state: waking
  /// the free instance is exactly what the retry is for.
  void _retry(WidgetRef ref) {
    unawaited(ref.read(serverWarmupProvider).warmUp());
    ref.invalidate(_homeProvider);
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final l = AppLocalizations.of(context)!;
    final feed = ref.watch(_homeProvider);

    return Scaffold(
      body: RefreshIndicator(
        onRefresh: () async {
          ref.invalidate(_homeProvider);
          try {
            await ref.read(_homeProvider.future);
          } catch (_) {
            // Surfaced by the ErrorView below.
          }
        },
        child: feed.when(
          loading: () => const ListSkeleton(),
          error: (error, stackTrace) {
            final api = error is ApiException ? error : null;
            if (ref.watch(serverWarmupProvider).shouldPresentAsWarming(api)) {
              return WarmingUpView(onRetry: () => _retry(ref));
            }
            return ErrorView(
              message: api?.message ?? error.toString(),
              onRetry: () => _retry(ref),
            );
          },
          data: (data) => _buildFeed(context, l, data),
        ),
      ),
    );
  }

  Widget _buildFeed(BuildContext context, AppLocalizations l, HomeFeed feed) {
    final isEmpty = feed.continueReading.isEmpty &&
        feed.latest.isEmpty &&
        feed.popular.isEmpty &&
        feed.genres.isEmpty;

    return CustomScrollView(
      physics: const AlwaysScrollableScrollPhysics(),
      slivers: <Widget>[
        SliverAppBar.large(
          title: Text(l.appTitle),
          backgroundColor: Theme.of(context).colorScheme.surface,
          foregroundColor: Theme.of(context).colorScheme.primary,
        ),
        if (isEmpty)
          SliverFillRemaining(
            hasScrollBody: false,
            child: Center(
              child: EmptyView(
                title: l.homeWelcomeTitle,
                subtitle: l.homeWelcomeSubtitle,
                icon: Icons.auto_stories_outlined,
              ),
            ),
          )
        else ...<Widget>[
          SliverToBoxAdapter(child: _continueReading(context, l, feed)),
          SliverToBoxAdapter(
            child: _rail(
              context,
              title: l.homeLatest,
              titles: feed.latest,
            ),
          ),
          SliverToBoxAdapter(
            child: _rail(
              context,
              title: l.homePopular,
              titles: feed.popular,
            ),
          ),
          if (feed.genres.isNotEmpty)
            SliverToBoxAdapter(child: _genres(context, l, feed)),
          const SliverToBoxAdapter(child: SizedBox(height: 24)),
        ],
      ],
    );
  }

  Widget _continueReading(BuildContext context, AppLocalizations l, HomeFeed feed) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        SectionHeader(
          title: l.homeContinueReading,
          onSeeAll: () => context.go('/catalog'),
        ),
        if (feed.continueReading.isEmpty)
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
            child: Text(
              l.homeNoHistory,
              style: theme.textTheme.bodyMedium
                  ?.copyWith(color: theme.colorScheme.onSurfaceVariant),
            ),
          )
        else
          SizedBox(
            height: _historyRailHeight,
            child: ListView.separated(
              scrollDirection: Axis.horizontal,
              padding: const EdgeInsets.symmetric(horizontal: 16),
              itemCount: feed.continueReading.length,
              separatorBuilder: (context, index) => const SizedBox(width: 12),
              itemBuilder: (context, index) {
                final entry = feed.continueReading[index];
                return _HistoryCard(
                  entry: entry,
                  onTap: () => context.push(
                    AppRoutes.reader(entry.chapterId, titleId: entry.titleId),
                  ),
                );
              },
            ),
          ),
      ],
    );
  }

  Widget _rail(
    BuildContext context, {
    required String title,
    required List<TitleCard> titles,
  }) {
    if (titles.isEmpty) return const SizedBox.shrink();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        SectionHeader(title: title, onSeeAll: () => context.go('/catalog')),
        SizedBox(
          height: _cardRailHeight,
          child: ListView.separated(
            scrollDirection: Axis.horizontal,
            padding: const EdgeInsets.symmetric(horizontal: 16),
            itemCount: titles.length,
            separatorBuilder: (context, index) => const SizedBox(width: 12),
            itemBuilder: (context, index) {
              final card = titles[index];
              return TitleCardTile(
                title: card,
                onTap: (title) => context.push(AppRoutes.title(title.id)),
              );
            },
          ),
        ),
      ],
    );
  }

  Widget _genres(BuildContext context, AppLocalizations l, HomeFeed feed) {
    final locale = Localizations.localeOf(context).languageCode;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        SectionHeader(
          title: l.homeGenres,
          onSeeAll: () => context.go('/catalog'),
        ),
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16),
          child: Wrap(
            spacing: 8,
            runSpacing: 8,
            children: <Widget>[
              for (final genre in feed.genres)
                ActionChip(
                  label: Text(genre.label(locale)),
                  onPressed: () => context.go(
                    '/catalog?q=${Uri.encodeComponent(genre.name)}',
                  ),
                ),
            ],
          ),
        ),
      ],
    );
  }
}

class _HistoryCard extends StatelessWidget {
  const _HistoryCard({super.key, required this.entry, required this.onTap});

  final HistoryEntry entry;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final progress = entry.progress.clamp(0.0, 1.0).toDouble();

    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(12),
      child: SizedBox(
        width: 100,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            CoverImage(url: entry.coverUrl, width: 100, height: 150),
            const SizedBox(height: 6),
            Text(
              entry.titleName,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: theme.textTheme.bodySmall,
            ),
            if (entry.chapterNumber != null)
              Text(
                '#${Formatters.chapterNumber(entry.chapterNumber)}',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: theme.textTheme.bodySmall
                    ?.copyWith(color: theme.colorScheme.onSurfaceVariant),
              ),
            const SizedBox(height: 4),
            LinearProgressIndicator(value: progress, minHeight: 4),
          ],
        ),
      ),
    );
  }
}
