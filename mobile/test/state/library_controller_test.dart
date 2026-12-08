import 'dart:async';

import 'package:fake_async/fake_async.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/library.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/models/recommendation.dart';
import 'package:sonora/api/models/rewrite.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/library_controller.dart';
import 'package:sonora/state/profile_controller.dart';

import '../support/fake_api.dart';

LibraryItem _row(int id, {Sentiment? verdict}) => LibraryItem(
  recommendationId: id,
  createdAt: DateTime.utc(2026, 10, 1),
  recommendation: Recommendation(
    id: 'spotify:$id',
    title: 'song $id',
    artist: 'artist',
    source: 'spotify',
    reason: '',
  ),
  verdict: verdict,
);

ProviderContainer _container(FakeApi api) {
  final container = ProviderContainer(
    overrides: [
      apiProvider.overrideWithValue(api),
      profileProvider.overrideWith(
        () => ProfileController(rewriteDelay: Duration.zero),
      ),
    ],
  );
  addTearDown(container.dispose);
  return container;
}

List<int> _ids(ProviderContainer container) => [
  for (final item in container.read(libraryProvider).items)
    item.recommendationId,
];

LibraryItem _shown(ProviderContainer container, int id) => container
    .read(libraryProvider)
    .items
    .singleWhere((item) => item.recommendationId == id);

void main() {
  test('a pending verdict survives a refresh returning the old one', () async {
    final api = FakeApi()..libraryPage = LibraryPage(items: [_row(1)]);
    final container = _container(api);
    final library = container.read(libraryProvider.notifier);
    await library.refresh();
    final verdict = Completer<VerdictResult>();
    api.pendingVerdict = verdict;

    final write = library.setVerdict(_shown(container, 1), Sentiment.positive);
    await library.refresh();

    final state = container.read(libraryProvider);
    expect(state.verdictOf(_shown(container, 1)), Sentiment.positive);
    verdict.complete(const VerdictResult());
    await write;
  });

  test('a stale search response is dropped', () {
    fakeAsync((async) {
      final api = FakeApi();
      final container = _container(api);
      final library = container.read(libraryProvider.notifier);
      final older = Completer<LibraryPage>();
      api.pendingLibrary = older;
      library.setQuery('old');
      async.elapse(const Duration(milliseconds: 300));
      final newer = Completer<LibraryPage>();
      api.pendingLibrary = newer;
      library.setQuery('new');
      async.elapse(const Duration(milliseconds: 300));

      newer.complete(LibraryPage(items: [_row(2)]));
      async.flushMicrotasks();
      older.complete(LibraryPage(items: [_row(1)]));
      async.flushMicrotasks();

      expect(_ids(container), [2]);
    });
  });

  test(
    'a list request started before a write is dropped and the reissue lands',
    () async {
      final api = FakeApi()..libraryPage = LibraryPage(items: [_row(1)]);
      final container = _container(api);
      final library = container.read(libraryProvider.notifier);
      await library.refresh();
      final stale = Completer<LibraryPage>();
      api.pendingLibrary = stale;
      final load = library.refresh();
      final reissued = Completer<LibraryPage>();
      api.pendingLibrary = reissued;

      await library.setVerdict(_shown(container, 1), Sentiment.positive);
      stale.complete(LibraryPage(items: [_row(3), _row(1)]));
      await load;
      reissued.complete(
        LibraryPage(
          items: [
            _row(2),
            _row(1, verdict: Sentiment.positive),
          ],
        ),
      );
      await pumpEventQueue();

      expect(_ids(container), [2, 1]);
      expect(_shown(container, 1).verdict, Sentiment.positive);
    },
  );

  test('a verdict is a no-op while the profile is being rewritten', () async {
    final api = FakeApi()..libraryPage = LibraryPage(items: [_row(1)]);
    final container = _container(api);
    await container.read(profileProvider.future);
    final library = container.read(libraryProvider.notifier);
    await library.refresh();
    container.read(profileProvider.notifier).beginRewrite(RewriteOrigin.edit);

    await library.setVerdict(_shown(container, 1), Sentiment.positive);

    expect(container.read(libraryProvider).pending, isNull);
    expect(_shown(container, 1).verdict, isNull);
  });

  test(
    'a written row outlives a reissue that omits it, until the filter changes',
    () async {
      final api = FakeApi()
        ..libraryPage = LibraryPage(items: [_row(2), _row(1)]);
      final container = _container(api);
      final library = container.read(libraryProvider.notifier);
      await library.refresh();
      final page = Completer<LibraryPage>();
      api.pendingLibrary = page;
      final load = library.refresh();

      await library.setVerdict(_shown(container, 1), Sentiment.negative);
      page.complete(LibraryPage(items: [_row(2)]));
      await load;
      await pumpEventQueue();
      expect(_ids(container), [2, 1]);

      api
        ..pendingLibrary = null
        ..libraryPage = LibraryPage(items: [_row(2)]);
      await library.setFilter(LibraryFilter.liked);
      expect(_ids(container), [2]);
    },
  );

  test(
    'a failed first page after a filter change drops the old cursor',
    () async {
      final api = FakeApi()
        ..libraryPage = LibraryPage(items: [_row(1)], nextCursor: 7);
      final container = _container(api);
      final library = container.read(libraryProvider.notifier);
      await library.refresh();

      api
        ..libraryError = const ApiError(500, 'list failed')
        ..libraryPage = LibraryPage(items: [_row(2)]);
      await library.setFilter(LibraryFilter.liked);
      api.libraryError = null;
      await library.loadMore();

      final state = container.read(libraryProvider);
      expect(state.items, isEmpty);
      expect(state.nextCursor, isNull);
    },
  );

  test(
    'an announced rewrite holds the card from the send to the reload, and a failed send drops it',
    () async {
      const seed = Profile(
        displayText: 'v1',
        tasteFeatures: TasteFeatures(genres: ['jazz']),
        version: 1,
        preferredCatalog: 'spotify',
      );
      final api = FakeApi()
        ..profile = seed
        ..libraryPage = LibraryPage(
          items: [_row(2), _row(1)],
          rewriteOnNextVerdict: true,
        );
      final container = _container(api);
      await container.read(profileProvider.future);
      final library = container.read(libraryProvider.notifier);
      await library.refresh();
      bool rewriting() => container.read(profileProvider).value!.rewriting;

      final verdict = Completer<VerdictResult>();
      api.pendingVerdict = verdict;
      final write = library.setVerdict(
        _shown(container, 1),
        Sentiment.positive,
      );
      expect(rewriting(), isTrue);

      api.profile = seed.copyWith(displayText: 'v2', version: 2);
      verdict.complete(
        const VerdictResult(
          rewrite: RewriteFields(
            rewritten: true,
            displayText: 'v2',
            profileVersion: 2,
          ),
          rewriteOnNextVerdict: true,
        ),
      );
      await write;
      await pumpEventQueue();
      expect(rewriting(), isFalse);
      expect(container.read(profileProvider).value!.profile!.version, 2);

      final failing = Completer<VerdictResult>();
      api.pendingVerdict = failing;
      final failed = library.setVerdict(
        _shown(container, 2),
        Sentiment.negative,
      );
      expect(rewriting(), isTrue);
      failing.completeError(const ApiError(500, 'verdict failed'));
      await failed;
      await pumpEventQueue();
      expect(rewriting(), isFalse);
    },
  );
}
