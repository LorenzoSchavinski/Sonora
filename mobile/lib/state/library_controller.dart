import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../api/api_error.dart';
import '../api/models/library.dart';
import '../api/models/recommendation.dart';
import '../api/sonora_api.dart';
import 'api_provider.dart';
import 'login_generation_provider.dart';
import 'profile_controller.dart';
import 'verdict_generation_provider.dart';

const _searchDebounce = Duration(milliseconds: 300);

/// The library list the grid and the detail pager both read.
class LibraryState {
  const LibraryState({
    this.filter = LibraryFilter.all,
    this.query = '',
    this.items = const [],
    this.nextCursor,
    this.loading = false,
    this.error,
    this.pending,
    this.rewriteOnNextVerdict = false,
  });

  final LibraryFilter filter;
  final String query;

  /// Newest first.
  final List<LibraryItem> items;

  /// Null once the last page is in.
  final int? nextCursor;
  final bool loading;

  /// The last list request's failure; null once a request succeeds or starts.
  final ApiError? error;

  /// The verdict write in flight, shown over the fetched row until it lands.
  final (int recommendationId, Sentiment sentiment)? pending;

  /// The server's word that the next verdict rewrites the profile.
  final bool rewriteOnNextVerdict;

  Sentiment? verdictOf(LibraryItem item) => switch (pending) {
    (final id, final sentiment) when id == item.recommendationId => sentiment,
    _ => item.verdict,
  };

  LibraryState copyWith({
    LibraryFilter? filter,
    String? query,
    List<LibraryItem>? items,
    bool? rewriteOnNextVerdict,
  }) => LibraryState(
    filter: filter ?? this.filter,
    query: query ?? this.query,
    items: items ?? this.items,
    nextCursor: nextCursor,
    loading: loading,
    error: error,
    pending: pending,
    rewriteOnNextVerdict: rewriteOnNextVerdict ?? this.rewriteOnNextVerdict,
  );
}

final libraryProvider = NotifierProvider<LibraryController, LibraryState>(
  LibraryController.new,
);

enum _Page { first, next }

class LibraryController extends Notifier<LibraryState> {
  Timer? _debounce;

  /// The list request in flight, reissued as is when a verdict write lands under it.
  _Page? _inFlight;

  /// Rows given a verdict since the last user driven refresh: a reissued first
  /// page keeps them even when the new verdict no longer fits the filter.
  final Map<int, LibraryItem> _written = {};

  /// Bumped by every refresh, filter or search change and verdict write, so
  /// a response captured under an older one is dropped.
  int _generation = 0;

  @override
  LibraryState build() {
    // Per account: each sign in and out resets the list.
    ref.watch(loginGenerationProvider);
    ref.onDispose(() => _debounce?.cancel());
    _inFlight = null;
    _generation = 0;
    _written.clear();
    // Loading from the start: the screen's first refresh runs post frame.
    return const LibraryState(loading: true);
  }

  SonoraApi get _api => ref.read(apiProvider);

  int get _session => ref.read(loginGenerationProvider);

  /// Reloads the first page; the current rows stay until it lands.
  Future<void> refresh() {
    _written.clear();
    _generation++;
    return _fetch(_Page.first);
  }

  Future<void> setFilter(LibraryFilter filter) async {
    if (filter == state.filter) return;
    state = state.copyWith(filter: filter);
    await refresh();
  }

  /// Debounced, and the query is only stored once it fires, so a page load in
  /// between still pages the list on screen.
  void setQuery(String query) {
    _debounce?.cancel();
    _debounce = Timer(_searchDebounce, () {
      state = state.copyWith(query: query);
      unawaited(refresh());
    });
  }

  /// Not debounced: a cleared field shows the whole list at once.
  void clearQuery() {
    _debounce?.cancel();
    if (state.query.isEmpty) return;
    state = state.copyWith(query: '');
    unawaited(refresh());
  }

  Future<void> loadMore() async {
    if (state.loading || state.nextCursor == null) return;
    await _fetch(_Page.next);
  }

  /// One write at a time and none during a rewrite: the backend may rewrite
  /// the profile inside the write's transaction.
  Future<void> setVerdict(LibraryItem item, Sentiment sentiment) async {
    final rewriting = ref.read(profileProvider).valueOrNull?.rewriting ?? false;
    // The backend has no delete for feedback, so a repeat tap is a no-op, not a clear.
    if (state.pending != null || rewriting || item.verdict == sentiment) return;
    final id = item.recommendationId;
    final session = _session;
    final profile = ref.read(profileProvider.notifier);
    // Announced by the server, so the card covers the write's real wait.
    final announced = state.rewriteOnNextVerdict
        ? profile.beginRewrite(RewriteOrigin.library)
        : null;
    var rewritten = false;
    _setPending((id, sentiment));
    try {
      final VerdictResult result;
      try {
        result = await _api.recommendationFeedback(id, sentiment);
      } on ApiError {
        // The fetched row was never touched, so dropping the overlay is the rollback.
        if (session == _session) _setPending(null);
        return;
      }
      if (session != _session) return;
      rewritten = result.rewrite.rewritten;
      final items = [
        for (final current in state.items)
          current.recommendationId == id
              ? current.copyWith(verdict: sentiment)
              : current,
      ];
      final written = items
          .where((row) => row.recommendationId == id)
          .firstOrNull;
      if (written != null) _written[id] = written;
      state = state.copyWith(
        items: items,
        rewriteOnNextVerdict: result.rewriteOnNextVerdict,
      );
      // A list request started before the write may carry the old verdict.
      _generation++;
      final inFlight = _inFlight;
      if (inFlight != null) unawaited(_fetch(inFlight));
      _setPending(null);
      if (announced == null) {
        profile.applyRewrite(result.rewrite, RewriteOrigin.library);
      }
      ref.read(verdictGenerationProvider.notifier).bump();
    } finally {
      if (announced != null) {
        unawaited(
          profile.finishRewrite(
            announced,
            RewriteOrigin.library,
            rewritten: rewritten,
          ),
        );
      }
    }
  }

  Future<void> _fetch(_Page page) async {
    final generation = _generation;
    final session = _session;
    _inFlight = page;
    _setList(items: state.items, nextCursor: state.nextCursor, loading: true);
    final LibraryPage result;
    try {
      result = await _api.listLibrary(
        filter: state.filter,
        query: state.query,
        cursor: page == _Page.next ? state.nextCursor : null,
      );
    } on ApiError catch (error) {
      if (generation != _generation || session != _session) return;
      _inFlight = null;
      // A failed first page leaves the old list and cursor, which no longer match the filter.
      final keepList = page == _Page.next;
      _setList(
        items: keepList ? state.items : const [],
        nextCursor: keepList ? state.nextCursor : null,
        loading: false,
        error: error,
      );
      return;
    }
    if (generation != _generation || session != _session) return;
    _inFlight = null;
    _setList(
      items: _merge(
        result.items,
        page == _Page.first ? _written.values : state.items,
      ),
      nextCursor: result.nextCursor,
      loading: false,
      rewriteOnNextVerdict: result.rewriteOnNextVerdict,
    );
  }

  void _setList({
    required List<LibraryItem> items,
    required int? nextCursor,
    required bool loading,
    ApiError? error,
    bool? rewriteOnNextVerdict,
  }) => state = LibraryState(
    filter: state.filter,
    query: state.query,
    items: items,
    nextCursor: nextCursor,
    loading: loading,
    error: error,
    pending: state.pending,
    rewriteOnNextVerdict: rewriteOnNextVerdict ?? state.rewriteOnNextVerdict,
  );

  void _setPending((int, Sentiment)? pending) => state = LibraryState(
    filter: state.filter,
    query: state.query,
    items: state.items,
    nextCursor: state.nextCursor,
    loading: state.loading,
    error: state.error,
    pending: pending,
    rewriteOnNextVerdict: state.rewriteOnNextVerdict,
  );
}

/// [fresh] wins on a shared row; newest first, as the backend pages them.
List<LibraryItem> _merge(List<LibraryItem> fresh, Iterable<LibraryItem> kept) {
  final ids = {for (final item in fresh) item.recommendationId};
  return [
    ...fresh,
    ...kept.where((item) => !ids.contains(item.recommendationId)),
  ]..sort((a, b) => b.recommendationId.compareTo(a.recommendationId));
}
