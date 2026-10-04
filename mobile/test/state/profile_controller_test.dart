import 'package:fake_async/fake_async.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/models/proposal.dart';
import 'package:sonora/api/models/rewrite.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/profile_controller.dart';

import '../support/fake_api.dart';

const _seed = Profile(
  displayText: 'v1',
  tasteFeatures: TasteFeatures(genres: ['jazz']),
  version: 1,
  preferredCatalog: 'spotify',
);

void main() {
  test(
    'an accepted confirm reloads the full profile, not just its display text',
    () async {
      final api = FakeApi()..profile = _seed;
      final container = ProviderContainer(
        overrides: [apiProvider.overrideWithValue(api)],
      );
      addTearDown(container.dispose);
      await container.read(profileProvider.future);

      // The backend applies the proposal to taste_features, which confirm's own
      // response never carries, so the client has to go back for the full profile.
      api.profile = _seed.copyWith(
        tasteFeatures: const TasteFeatures(genres: ['jazz', 'ambient']),
        version: 2,
      );
      final controller = container.read(profileProvider.notifier);

      await controller.confirm(
        const Proposal(id: 1, summary: 'more ambient'),
        accept: true,
      );
      await pumpEventQueue();

      expect(
        container.read(profileProvider).value?.profile?.tasteFeatures.genres,
        ['jazz', 'ambient'],
      );
      expect(container.read(profileProvider).value?.profile?.version, 2);
    },
  );

  test('an older delayed rewrite reveal cannot overwrite a newer one', () {
    fakeAsync((async) {
      final api = FakeApi()..profile = _seed;
      final container = ProviderContainer(
        overrides: [
          apiProvider.overrideWithValue(api),
          profileProvider.overrideWith(
            () => ProfileController(
              rewriteDelay: const Duration(milliseconds: 20),
            ),
          ),
        ],
      );
      addTearDown(container.dispose);
      container.read(profileProvider.future);
      async.flushMicrotasks();
      final controller = container.read(profileProvider.notifier);

      controller.applyRewrite(
        const RewriteFields(
          rewritten: true,
          displayText: 'stale',
          profileVersion: 2,
        ),
      );
      async.elapse(const Duration(milliseconds: 5));
      controller.applyRewrite(
        const RewriteFields(
          rewritten: true,
          displayText: 'fresh',
          profileVersion: 3,
        ),
      );
      async.elapse(const Duration(milliseconds: 40));

      expect(container.read(profileProvider).value?.profile?.displayText, 'fresh');
      expect(container.read(profileProvider).value?.profile?.version, 3);
      expect(container.read(profileProvider).value?.rewriting, isFalse);
    });
  });

  test(
    'a failed rewrite reload still unblocks the composer, on the old profile',
    () {
      fakeAsync((async) {
        final api = FakeApi()..profile = _seed;
        final container = ProviderContainer(
          overrides: [
            apiProvider.overrideWithValue(api),
            profileProvider.overrideWith(
              () => ProfileController(
                rewriteDelay: const Duration(milliseconds: 10),
              ),
            ),
          ],
        );
        addTearDown(container.dispose);
        container.read(profileProvider.future);
        async.flushMicrotasks();
        final controller = container.read(profileProvider.notifier);
        api.failMeOnce = true;

        // refreshProfile: true takes the me()-reload path that can fail.
        controller.applyRewrite(
          const RewriteFields(rewritten: true),
          refreshProfile: true,
        );
        async.elapse(const Duration(milliseconds: 40));

        expect(container.read(profileProvider).value?.rewriting, isFalse);
        expect(container.read(profileProvider).value?.profile?.displayText, 'v1');
      });
    },
  );

  test('a catalog change rolls back on api failure', () async {
    final api = FakeApi()
      ..profile = _seed
      ..editError = const ApiError(500, 'server hiccup');
    final container = ProviderContainer(
      overrides: [apiProvider.overrideWithValue(api)],
    );
    addTearDown(container.dispose);
    await container.read(profileProvider.future);
    final controller = container.read(profileProvider.notifier);

    final pending = controller.setCatalog('deezer');
    // The tile flips before the api answers.
    expect(_catalog(container), 'deezer');

    await pending;
    expect(_catalog(container), 'spotify');
  });

  test(
    'a rewrite still reveals after the provider is invalidated and rebuilt',
    () async {
      final api = FakeApi()..profile = _seed;
      final container = ProviderContainer(
        overrides: [
          apiProvider.overrideWithValue(api),
          profileProvider.overrideWith(
            () => ProfileController(rewriteDelay: Duration.zero),
          ),
        ],
      );
      addTearDown(container.dispose);
      await container.read(profileProvider.future);

      // A sign-out (or a second sign-in) rebuilds the provider; riverpod
      // reuses this same notifier instance, calling build() again on it.
      container.invalidate(profileProvider);
      await container.read(profileProvider.future);

      final controller = container.read(profileProvider.notifier);
      controller.applyRewrite(
        const RewriteFields(rewritten: true, displayText: 'rewritten', profileVersion: 2),
      );
      await pumpEventQueue();

      expect(container.read(profileProvider).value?.profile?.displayText, 'rewritten');
      expect(container.read(profileProvider).value?.rewriting, isFalse);
    },
  );

  test(
    'a rewrite scheduled before an invalidate cannot land on the rebuilt profile',
    () {
      fakeAsync((async) {
        final api = FakeApi()..profile = _seed;
        final container = ProviderContainer(
          overrides: [
            apiProvider.overrideWithValue(api),
            profileProvider.overrideWith(
              () => ProfileController(
                rewriteDelay: const Duration(milliseconds: 20),
              ),
            ),
          ],
        );
        addTearDown(container.dispose);
        container.read(profileProvider.future);
        async.flushMicrotasks();
        final controller = container.read(profileProvider.notifier);

        controller.applyRewrite(
          const RewriteFields(
            rewritten: true,
            displayText: 'stale',
            profileVersion: 2,
          ),
        );

        // A sign-out (or a second sign-in) rebuilds the provider mid-delay;
        // the reused instance rebuilds onto a different account's profile.
        api.profile = _seed.copyWith(displayText: 'other', version: 1);
        container.invalidate(profileProvider);
        container.read(profileProvider.future);
        async.flushMicrotasks();

        var doneEvents = 0;
        final subscription = controller.events.listen((event) {
          if (event is ProfileRewriteDone) doneEvents++;
        });
        addTearDown(subscription.cancel);

        async.elapse(const Duration(milliseconds: 40));

        expect(
          container.read(profileProvider).value?.profile?.displayText,
          'other',
        );
        expect(container.read(profileProvider).value?.rewriting, isFalse);
        expect(doneEvents, 0);
      });
    },
  );
}

String? _catalog(ProviderContainer container) =>
    container.read(profileProvider).value?.profile?.preferredCatalog;
