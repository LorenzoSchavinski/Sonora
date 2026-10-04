import 'dart:async';

import 'package:fake_async/fake_async.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/models/generation_job.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/generation_controller.dart';
import 'package:sonora/state/profile_controller.dart';
import 'package:sonora/state/shared_preferences_provider.dart';

import '../support/fake_api.dart';
import '../support/prefs.dart';

/// The key the controller parks a running job under.
const _jobKey = 'generation_job_id';

/// One poll of the controller's fast interval.
const _poll = Duration(milliseconds: 1500);

const _seed = Profile(
  displayText: 'v1',
  tasteFeatures: TasteFeatures(genres: ['jazz']),
  version: 1,
  preferredCatalog: 'spotify',
);

void main() {
  test('a generation job polls through to its profile', () async {
    final prefs = await mockPrefsOverride();
    fakeAsync((async) {
      final api = FakeApi()
        ..jobPolls = const [
          GenerationJob(
            status: GenerationStatus.running,
            source: GenerationSource.description,
            stage: GenerationStage.enriching,
            done: 2,
            total: 5,
          ),
          GenerationJob(
            status: GenerationStatus.succeeded,
            source: GenerationSource.description,
            profile: _seed,
          ),
        ];
      final container = _container(api, prefs);
      final controller = _ready(container, async);

      unawaited(controller.generateFromText('warm guitars'));
      async.elapse(_poll);

      expect(container.read(generationProvider)?.value?.done, 2);
      expect(container.read(generationProvider)?.value?.total, 5);
      expect(_storedJob(container), 'job-1');

      async.elapse(_poll);

      expect(container.read(profileProvider).value?.profile, _seed);
      expect(_storedJob(container), isNull);
    });
  });

  test('a failed job surfaces its message and clears the id', () async {
    final prefs = await mockPrefsOverride();
    fakeAsync((async) {
      final api = FakeApi()
        ..jobPolls = const [
          GenerationJob(
            status: GenerationStatus.failed,
            source: GenerationSource.playlist,
            error: GenerationFailure(
              message: 'that playlist is unreachable.',
            ),
          ),
        ];
      final container = _container(api, prefs);
      final controller = _ready(container, async);

      unawaited(
        controller.generateFromPlaylist('https://open.spotify.com/playlist/x'),
      );
      async.elapse(_poll);

      expect(
        container.read(generationProvider)?.error,
        isA<GenerationFailure>().having(
          (e) => e.message,
          'message',
          'that playlist is unreachable.',
        ),
      );
      expect(_storedJob(container), isNull);
    });
  });

  test(
    'a generation survives two consecutive poll errors then completes',
    () async {
      final prefs = await mockPrefsOverride();
      fakeAsync((async) {
        final api = FakeApi()
          ..jobErrors = [Exception('offline'), Exception('offline')]
          ..jobPolls = const [
            GenerationJob(
              status: GenerationStatus.succeeded,
              source: GenerationSource.description,
              profile: _seed,
            ),
          ];
        final container = _container(api, prefs);
        final controller = _ready(container, async);

        unawaited(controller.generateFromText('warm guitars'));
        async.elapse(_poll);
        async.elapse(_poll);

        expect(container.read(generationProvider)!.hasError, isFalse);

        async.elapse(_poll);

        expect(container.read(profileProvider).value?.profile, _seed);
        expect(_storedJob(container), isNull);
      });
    },
  );

  test('a superseded job cannot fail the generation that replaced it', () async {
    final prefs = await mockPrefsOverride();
    fakeAsync((async) {
      final api = FakeApi()
        ..jobPollsById = const {
          'job-1': [
            GenerationJob(
              status: GenerationStatus.interrupted,
              source: GenerationSource.description,
            ),
          ],
          'job-2': [
            GenerationJob(
              status: GenerationStatus.running,
              source: GenerationSource.playlist,
              stage: GenerationStage.enriching,
              done: 3,
              total: 5,
            ),
          ],
        };
      final container = _container(api, prefs);
      final controller = _ready(container, async);

      unawaited(controller.generateFromText('warm guitars'));
      async.elapse(const Duration(milliseconds: 500));
      api.jobId = 'job-2';
      unawaited(
        controller.generateFromPlaylist('https://open.spotify.com/playlist/x'),
      );
      // job-1's poll answers interrupted while job-2's is still in flight.
      async.elapse(const Duration(milliseconds: 1400));

      expect(container.read(generationProvider)!.hasError, isFalse);

      async.elapse(_poll);

      expect(container.read(generationProvider)?.value?.done, 3);
      expect(_storedJob(container), 'job-2');
    });
  });

  test('a job id left by a killed run resumes on the next one', () async {
    final prefs = await mockPrefsOverride({_jobKey: 'job-9'});
    fakeAsync((async) {
      final api = FakeApi()
        ..jobPolls = const [
          GenerationJob(
            status: GenerationStatus.succeeded,
            source: GenerationSource.playlist,
            profile: _seed,
          ),
        ];
      final container = _container(api, prefs);
      final controller = _ready(container, async);

      bool? resumed;
      unawaited(controller.resume().then((value) => resumed = value));
      async.elapse(_poll);

      expect(resumed, isTrue);
      expect(api.lastJobId, 'job-9');
      expect(container.read(profileProvider).value?.profile, _seed);
    });
  });
}

ProviderContainer _container(FakeApi api, Override prefs) => ProviderContainer(
  overrides: [apiProvider.overrideWithValue(api), prefs],
);

/// Settles the initial me() so a finished job lands on a built profile.
GenerationController _ready(ProviderContainer container, FakeAsync async) {
  addTearDown(container.dispose);
  container.read(profileProvider.future);
  async.flushMicrotasks();
  return container.read(generationProvider.notifier);
}

String? _storedJob(ProviderContainer container) =>
    container.read(sharedPreferencesProvider).getString(_jobKey);
