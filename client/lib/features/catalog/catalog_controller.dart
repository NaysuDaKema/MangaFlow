import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/data/repositories/catalog_repository.dart';

/// Immutable view state of the catalog screen (contract §18).
class CatalogState {
  const CatalogState({
    required this.query,
    this.items = const <TitleCard>[],
    this.genres = const <Genre>[],
    this.isLoading = false,
    this.isLoadingMore = false,
    this.hasMore = false,
    this.error,
    this.errorKind,
  });

  /// State used before [CatalogController.init] has run.
  const CatalogState.initial() : this(query: const CatalogQuery());

  final CatalogQuery query;
  final List<TitleCard> items;
  final List<Genre> genres;
  final bool isLoading;
  final bool isLoadingMore;
  final bool hasMore;
  final String? error;

  /// Failure class behind [error]; `null` while there is no error.
  ///
  /// Needed so the screen can tell «сервер просыпается» ([ApiErrorKind.warmingUp])
  /// from a real failure without matching on the message text.
  final ApiErrorKind? errorKind;

  /// [clearError] is needed because [error] is nullable and a plain
  /// `error ?? this.error` would make it impossible to drop a stale error.
  CatalogState copyWith({
    CatalogQuery? query,
    List<TitleCard>? items,
    List<Genre>? genres,
    bool? isLoading,
    bool? isLoadingMore,
    bool? hasMore,
    String? error,
    ApiErrorKind? errorKind,
    bool clearError = false,
  }) {
    return CatalogState(
      query: query ?? this.query,
      items: items ?? this.items,
      genres: genres ?? this.genres,
      isLoading: isLoading ?? this.isLoading,
      isLoadingMore: isLoadingMore ?? this.isLoadingMore,
      hasMore: hasMore ?? this.hasMore,
      error: clearError ? null : (error ?? this.error),
      errorKind: clearError ? null : (errorKind ?? this.errorKind),
    );
  }
}

/// Owns catalog paging/filter state. Never throws into the widget tree: every
/// failure is folded into [CatalogState.error].
class CatalogController extends StateNotifier<CatalogState> {
  CatalogController(this._repo) : super(const CatalogState.initial());

  final CatalogRepository _repo;

  /// Token of the request that currently owns the item list. Cancelled and
  /// recreated on every new query / refresh.
  CancelToken? _inFlight;

  bool _disposed = false;

  /// Loads the genre list and the first page for the current query.
  Future<void> init() async {
    if (_disposed) return;
    await Future.wait<void>(<Future<void>>[
      _loadGenres(),
      applyQuery(state.query),
    ]);
  }

  /// Applies [next] and (re)loads page 1.
  Future<void> applyQuery(CatalogQuery next) async {
    if (_disposed) return;

    final query = next.copyWith(page: 1);
    final token = _startRequest();

    state = state.copyWith(
      query: query,
      isLoading: true,
      isLoadingMore: false,
      clearError: true,
    );

    try {
      final page = await _repo.search(query, cancelToken: token);
      if (!_isCurrent(token)) return;
      state = state.copyWith(
        items: page.items,
        hasMore: page.hasMore,
        isLoading: false,
        clearError: true,
      );
    } catch (error) {
      if (!_isCurrent(token)) return;
      state = state.copyWith(
        isLoading: false,
        error: _describe(error),
        errorKind: _kindOf(error),
      );
    }
  }

  /// Appends the next page. No-ops while another request is running or when
  /// the backend reported the last page.
  Future<void> loadMore() async {
    if (_disposed) return;
    final current = state;
    if (current.isLoading || current.isLoadingMore || !current.hasMore) return;

    final query = current.query.copyWith(page: current.query.page + 1);
    final token = _startRequest();

    state = state.copyWith(isLoadingMore: true, clearError: true);

    try {
      final page = await _repo.search(query, cancelToken: token);
      if (!_isCurrent(token)) return;
      state = state.copyWith(
        query: query,
        items: <TitleCard>[...state.items, ...page.items],
        hasMore: page.hasMore,
        isLoadingMore: false,
        clearError: true,
      );
    } catch (error) {
      if (!_isCurrent(token)) return;
      state = state.copyWith(
        isLoadingMore: false,
        error: _describe(error),
        errorKind: _kindOf(error),
      );
    }
  }

  /// Reloads page 1 keeping the active filters.
  Future<void> refresh() => applyQuery(state.query);

  /// Drops every filter, keeping the page size.
  void resetFilters() {
    if (_disposed) return;
    unawaited(applyQuery(CatalogQuery(pageSize: state.query.pageSize)));
  }

  @override
  void dispose() {
    _disposed = true;
    _inFlight?.cancel('catalog controller disposed');
    _inFlight = null;
    super.dispose();
  }

  CancelToken _startRequest() {
    _inFlight?.cancel('superseded by a new catalog query');
    final token = CancelToken();
    _inFlight = token;
    return token;
  }

  /// True when [token] is still the request that owns the state.
  bool _isCurrent(CancelToken token) =>
      !_disposed && identical(_inFlight, token) && !token.isCancelled;

  String _describe(Object error) =>
      error is ApiException ? error.message : error.toString();

  /// Failure class of [error]; drives the «сервер просыпается» state.
  ApiErrorKind _kindOf(Object error) =>
      error is ApiException ? error.kind : ApiErrorKind.unknown;

  Future<void> _loadGenres() async {
    try {
      final genres = await _repo.genres();
      if (_disposed) return;
      state = state.copyWith(genres: genres);
    } catch (_) {
      // Genres are decorative: a failure must not break the catalog.
    }
  }
}

final catalogControllerProvider =
    StateNotifierProvider.autoDispose<CatalogController, CatalogState>(
  (ref) => CatalogController(ref.watch(catalogRepositoryProvider)),
);
