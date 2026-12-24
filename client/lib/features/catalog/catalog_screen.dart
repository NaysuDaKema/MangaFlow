import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/config/app_constants.dart';
import 'package:mangaflow/core/router/app_router.dart';
import 'package:mangaflow/core/utils/debouncer.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/features/catalog/catalog_controller.dart';
import 'package:mangaflow/features/catalog/widgets/filters_panel.dart';
import 'package:mangaflow/features/catalog/widgets/filters_sheet.dart';
import 'package:mangaflow/features/catalog/widgets/sort_menu.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/empty_view.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/shimmer.dart';
import 'package:mangaflow/widgets/title_grid.dart';
import 'package:mangaflow/widgets/warming_up_view.dart';

/// Distance from the bottom at which the next page is requested.
const double _loadMoreThreshold = 400;

class CatalogScreen extends ConsumerStatefulWidget {
  const CatalogScreen({super.key, this.initialQuery});

  /// Raw `q` query parameter of `/catalog`, applied once the first frame is up.
  final String? initialQuery;

  @override
  ConsumerState<CatalogScreen> createState() => _CatalogScreenState();
}

class _CatalogScreenState extends ConsumerState<CatalogScreen> {
  final TextEditingController _searchController = TextEditingController();
  final Debouncer _debouncer = Debouncer(delay: AppConstants.searchDebounce);

  @override
  void initState() {
    super.initState();

    final initial = widget.initialQuery;
    if (initial != null && initial.isNotEmpty) {
      _searchController.text = initial;
    }

    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final controller = ref.read(catalogControllerProvider.notifier);
      controller.init();
      if (initial != null && initial.isNotEmpty) {
        controller.applyQuery(
          ref.read(catalogControllerProvider).query.copyWith(q: initial),
        );
      }
    });
  }

  @override
  void didUpdateWidget(covariant CatalogScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    final next = widget.initialQuery;
    if (next == null || next.isEmpty || next == oldWidget.initialQuery) return;
    _debouncer.cancel();
    _searchController.text = next;
    _apply(q: next);
  }

  @override
  void dispose() {
    _debouncer.dispose();
    _searchController.dispose();
    super.dispose();
  }

  void _apply({String? q, String? sort}) {
    final current = ref.read(catalogControllerProvider).query;
    unawaited(
      ref
          .read(catalogControllerProvider.notifier)
          .applyQuery(current.copyWith(q: q, sort: sort)),
    );
  }

  @override
  Widget build(BuildContext context) {
    final l = AppLocalizations.of(context)!;
    final state = ref.watch(catalogControllerProvider);
    final controller = ref.read(catalogControllerProvider.notifier);
    final isDesktop =
        MediaQuery.sizeOf(context).width >= AppConfig.desktopBreakpoint;

    // A reset from the filters panel clears `q`; keep the search field in sync.
    ref.listen<CatalogState>(catalogControllerProvider, (previous, next) {
      final q = next.query.q ?? '';
      if (q.isEmpty && _searchController.text.isNotEmpty) {
        _searchController.clear();
      }
    });

    return Scaffold(
      appBar: AppBar(
        title: Text(l.catalogTitle),
        actions: <Widget>[
          SortMenu(
            value: state.query.sort,
            onChanged: (value) => _apply(sort: value),
          ),
          if (!isDesktop)
            IconButton(
              tooltip: l.catalogFilters,
              icon: const Icon(Icons.tune),
              onPressed: () => showFiltersSheet(
                context,
                state: state,
                controller: controller,
              ),
            ),
          const SizedBox(width: 4),
        ],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(60),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
            child: TextField(
              controller: _searchController,
              textInputAction: TextInputAction.search,
              decoration: InputDecoration(
                hintText: l.catalogSearchHint,
                prefixIcon: const Icon(Icons.search),
                isDense: true,
                border: const OutlineInputBorder(),
              ),
              onChanged: (value) => _debouncer.run(() => _apply(q: value)),
              onSubmitted: (value) {
                _debouncer.cancel();
                _apply(q: value);
              },
            ),
          ),
        ),
      ),
      body: RefreshIndicator(
        onRefresh: controller.refresh,
        child: LayoutBuilder(
          builder: (context, constraints) {
            final area = _buildArea(context, l, state, controller);
            if (constraints.maxWidth >= AppConfig.desktopBreakpoint) {
              return Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: <Widget>[
                  SizedBox(
                    width: 280,
                    child: FiltersPanel(state: state, controller: controller),
                  ),
                  const VerticalDivider(width: 1),
                  Expanded(child: area),
                ],
              );
            }
            return area;
          },
        ),
      ),
    );
  }

  Widget _buildArea(
    BuildContext context,
    AppLocalizations l,
    CatalogState state,
    CatalogController controller,
  ) {
    if (state.isLoading && state.items.isEmpty) {
      return const TitleGridSkeleton();
    }
    if (state.error != null && state.items.isEmpty) {
      if (ref.watch(serverWarmupProvider).presentsAsWarming(state.errorKind)) {
        return WarmingUpView(
          onRetry: () {
            unawaited(ref.read(serverWarmupProvider).warmUp());
            unawaited(controller.refresh());
          },
        );
      }
      return ErrorView(message: state.error!, onRetry: controller.refresh);
    }
    if (state.items.isEmpty) {
      return EmptyView(
        title: l.catalogEmptyTitle,
        subtitle: l.catalogEmptySubtitle,
        icon: Icons.search_off,
      );
    }

    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
          child: Text(
            l.catalogResultsCount(state.items.length),
            style: theme.textTheme.labelLarge
                ?.copyWith(color: theme.colorScheme.onSurfaceVariant),
          ),
        ),
        Expanded(
          child: NotificationListener<ScrollNotification>(
            onNotification: (notification) {
              final metrics = notification.metrics;
              if (metrics.pixels >= metrics.maxScrollExtent - _loadMoreThreshold) {
                unawaited(controller.loadMore());
              }
              return false;
            },
            child: TitleGrid(
              titles: state.items,
              onTap: (title) => context.push(AppRoutes.title(title.id)),
              onLoadMore: controller.loadMore,
              isLoadingMore: state.isLoadingMore,
              padding: const EdgeInsets.fromLTRB(16, 0, 16, 24),
            ),
          ),
        ),
      ],
    );
  }
}
