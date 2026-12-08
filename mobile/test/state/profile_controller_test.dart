import 'dart:async';

import 'package:fake_async/fake_async.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/models/proposal.dart';
import 'package:sonora/api/models/rewrite.dart';
import 'package:sonora/api/sonora_api.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/login_generation_provider.dart';
import 'package:sonora/state/profile_controller.dart';

import '../support/fake_api.dart';

const _seed = Profile(
  displayText: 'v1',
  tasteFeatures: TasteFeatures(genres: ['jazz']),
  version: 1,
  preferredCatalog: 'spotify',
);

ProviderContainer _container(FakeApi api, {Duration? rewriteDelay}) {
  final container = ProviderContainer(
    overrides: [
      apiProvider.overrideWithValue(api),
      if (rewriteDelay != null)
        profileProvider.overrideWith(
          () => ProfileController(rewriteDelay: rewriteDelay),
        ),
    ],
  );
  addTearDown(container.dispose);
  return container;
}

void main() {
  test(
    'an accepted confirm reloads the full profile, not just its display text',
    () async {
      final api = FakeApi()..profile = _seed;
      final container = _container(api);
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
      final container = _container(
        api,
        rewriteDelay: const Duration(milliseconds: 20),
      );
      container.read(profileProvider.future);
      async.flushMicrotasks();
      final controller = container.read(profileProvider.notifier);

      controller.applyRewrite(
        const RewriteFields(
          rewritten: true,
          displayText: 'stale',
          profileVersion: 2,
        ),
        RewriteOrigin.chat,
      );
      async.elapse(const Duration(milliseconds: 5));
      api.profile = _seed.copyWith(
        displayText: 'fresh',
        tasteFeatures: const TasteFeatures(genres: ['jazz', 'ambient']),
        version: 3,
      );
      controller.applyRewrite(
        const RewriteFields(
          rewritten: true,
          displayText: 'fresh',
          profileVersion: 3,
        ),
        RewriteOrigin.chat,
      );
      // Past the older reveal's deadline only: it must neither reload nor unblock.
      async.elapse(const Duration(milliseconds: 17));
      expect(container.read(profileProvider).value?.profile?.displayText, 'v1');
      expect(container.read(profileProvider).value?.rewriting, isTrue);

      async.elapse(const Duration(milliseconds: 20));
      final profile = container.read(profileProvider).value!.profile!;
      expect(profile.displayText, 'fresh');
      expect(profile.tasteFeatures.genres, ['jazz', 'ambient']);
      expect(profile.version, 3);
      expect(container.read(profileProvider).value?.rewriting, isFalse);
    });
  });

  test(
    'a failed rewrite reload still unblocks the composer, on the old profile',
    () {
      fakeAsync((async) {
        final api = FakeApi()..profile = _seed;
        final container = _container(
          api,
          rewriteDelay: const Duration(milliseconds: 10),
        );
        container.read(profileProvider.future);
        async.flushMicrotasks();
        final controller = container.read(profileProvider.notifier);
        api.failMeOnce = true;

        controller.applyRewrite(
          const RewriteFields(rewritten: true),
          RewriteOrigin.chat,
        );
        async.elapse(const Duration(milliseconds: 40));

        expect(container.read(profileProvider).value?.rewriting, isFalse);
        expect(
          container.read(profileProvider).value?.profile?.displayText,
          'v1',
        );
      });
    },
  );

  test(
    'a rewrite reload cannot undo a profile saved while it was in flight',
    () async {
      final api = FakeApi()..profile = _seed;
      final container = _container(api, rewriteDelay: Duration.zero);
      await container.read(profileProvider.future);
      final controller = container.read(profileProvider.notifier);

      final reload = api.pendingMe = Completer<MeResult>();
      controller.applyRewrite(
        const RewriteFields(rewritten: true),
        RewriteOrigin.chat,
      );
      await pumpEventQueue();
      api.pendingMe = null;
      final stale = _seed.copyWith(displayText: 'rewritten', version: 2);
      api.profile = stale;
      await controller.setCatalog('deezer');

      reload.complete(MeResult(profile: stale));
      await pumpEventQueue();

      expect(_catalog(container), 'deezer');
      expect(container.read(profileProvider).value?.profile?.version, 3);
      expect(container.read(profileProvider).value?.rewriting, isFalse);
    },
  );

  test(
    'a catalog rollback during a rewrite reload still ends on the rewritten profile',
    () async {
      final api = FakeApi()..profile = _seed;
      final container = _container(api, rewriteDelay: Duration.zero);
      await container.read(profileProvider.future);
      final controller = container.read(profileProvider.notifier);

      final rewritten = _seed.copyWith(displayText: 'rewritten', version: 2);
      api.profile = rewritten;
      final reload = api.pendingMe = Completer<MeResult>();
      controller.applyRewrite(
        const RewriteFields(rewritten: true),
        RewriteOrigin.chat,
      );
      await pumpEventQueue();
      api.pendingMe = null;
      api.editError = const ApiError(500, 'server hiccup');
      await controller.setCatalog('deezer');

      reload.complete(MeResult(profile: rewritten));
      await pumpEventQueue();

      final profile = container.read(profileProvider).value!.profile!;
      expect(profile.displayText, 'rewritten');
      expect(profile.version, 2);
      expect(profile.preferredCatalog, 'spotify');
      expect(container.read(profileProvider).value?.rewriting, isFalse);
    },
  );

  for (final fails in [false, true]) {
    test(
      'a catalog save that ${fails ? 'fails' : 'lands'} after a rewrite reload keeps the rewritten profile',
      () async {
        final api = FakeApi()..profile = _seed;
        final container = _container(api, rewriteDelay: Duration.zero);
        await container.read(profileProvider.future);
        final controller = container.read(profileProvider.notifier);

        final save = api.pendingEdit = Completer<EditResult>();
        final pending = controller.setCatalog('deezer');
        // The tile flips before the api answers.
        expect(_catalog(container), 'deezer');
        api.profile = _seed.copyWith(displayText: 'rewritten', version: 2);
        controller.applyRewrite(
          const RewriteFields(rewritten: true),
          RewriteOrigin.chat,
        );
        await pumpEventQueue();

        if (fails) {
          save.completeError(const ApiError(500, 'server hiccup'));
        } else {
          save.complete(
            EditResult(
              profile: _seed.copyWith(preferredCatalog: 'deezer'),
              rewrite: RewriteFields.none,
            ),
          );
        }
        await pending;

        final profile = container.read(profileProvider).value!.profile!;
        expect(profile.displayText, 'rewritten');
        expect(profile.version, 2);
        expect(profile.preferredCatalog, fails ? 'spotify' : 'deezer');
      },
    );
  }

  test('a catalog save during an in-flight one is ignored', () async {
    final api = FakeApi()..profile = _seed;
    final container = _container(api);
    await container.read(profileProvider.future);
    final controller = container.read(profileProvider.notifier);

    final save = api.pendingEdit = Completer<EditResult>();
    final first = controller.setCatalog('deezer');
    await controller.setCatalog('youtube');
    expect(_catalog(container), 'deezer');
    expect(container.read(profileProvider).value?.savingCatalog, isTrue);

    save.complete(
      EditResult(
        profile: _seed.copyWith(preferredCatalog: 'deezer'),
        rewrite: RewriteFields.none,
      ),
    );
    await first;

    expect(_catalog(container), 'deezer');
    expect(container.read(profileProvider).value?.savingCatalog, isFalse);
  });

  test(
    "an old account's rewrite completion cannot unblock the next account",
    () async {
      final api = FakeApi()..profile = _seed;
      final container = _container(api, rewriteDelay: Duration.zero);
      await container.read(profileProvider.future);
      final controller = container.read(profileProvider.notifier);

      final reload = api.pendingMe = Completer<MeResult>();
      controller.applyRewrite(
        const RewriteFields(rewritten: true),
        RewriteOrigin.chat,
      );
      await pumpEventQueue();
      api.pendingMe = null;
      api.profile = _seed.copyWith(displayText: 'other');
      container.read(loginGenerationProvider.notifier).bump();
      await container.read(profileProvider.future);

      var doneEvents = 0;
      final subscription = controller.events.listen((event) {
        if (event is ProfileRewriteDone) doneEvents++;
      });
      addTearDown(subscription.cancel);
      controller.beginRewrite(RewriteOrigin.library);

      reload.complete(const MeResult(profile: _seed));
      await pumpEventQueue();

      expect(
        container.read(profileProvider).value?.profile?.displayText,
        'other',
      );
      expect(container.read(profileProvider).value?.rewriting, isTrue);
      expect(doneEvents, 0);
    },
  );

  test(
    'a rewrite still reveals after the provider is invalidated and rebuilt',
    () async {
      final api = FakeApi()..profile = _seed;
      final container = _container(api, rewriteDelay: Duration.zero);
      await container.read(profileProvider.future);

      // A sign-out (or a second sign-in) rebuilds the provider; riverpod
      // reuses this same notifier instance, calling build() again on it.
      container.invalidate(profileProvider);
      await container.read(profileProvider.future);

      api.profile = _seed.copyWith(
        displayText: 'rewritten',
        tasteFeatures: const TasteFeatures(genres: ['ambient']),
        version: 2,
      );
      final controller = container.read(profileProvider.notifier);
      controller.applyRewrite(
        const RewriteFields(
          rewritten: true,
          displayText: 'rewritten',
          profileVersion: 2,
        ),
        RewriteOrigin.chat,
      );
      await pumpEventQueue();

      final profile = container.read(profileProvider).value!.profile!;
      expect(profile.displayText, 'rewritten');
      expect(profile.tasteFeatures.genres, ['ambient']);
      expect(profile.version, 2);
      expect(container.read(profileProvider).value?.rewriting, isFalse);
    },
  );

  test(
    'a rewrite scheduled before an invalidate cannot land on the rebuilt profile',
    () {
      fakeAsync((async) {
        final api = FakeApi()..profile = _seed;
        final container = _container(
          api,
          rewriteDelay: const Duration(milliseconds: 20),
        );
        container.read(profileProvider.future);
        async.flushMicrotasks();
        final controller = container.read(profileProvider.notifier);

        controller.applyRewrite(
          const RewriteFields(
            rewritten: true,
            displayText: 'stale',
            profileVersion: 2,
          ),
          RewriteOrigin.chat,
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
