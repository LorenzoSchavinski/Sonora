import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/sonora_api.dart';
import 'package:sonora/features/profile/detail_screen.dart';
import 'package:sonora/features/setup/setup_screen.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/profile_controller.dart';

import '../../support/fake_api.dart';
import '../../support/prefs.dart';
import '../../support/pump.dart';
import '../../support/pump_app.dart';

void main() {
  testWidgets('a failed save keeps edit mode and shows an inline error', (
    tester,
  ) async {
    final container = await _pump(
      tester,
      api: _FailingEdit(),
      withProfile: true,
    );
    await pumpFor(tester, const Duration(milliseconds: 800));

    await tester.tap(find.text('edit profile'));
    await pumpFor(tester, const Duration(milliseconds: 400));

    await tester.enterText(
      find.byType(TextField).first,
      'a rewritten opening line',
    );
    await tester.tap(find.text('done'));
    await pumpFor(tester, const Duration(milliseconds: 400));

    expect(find.text('done'), findsOneWidget);
    expect(
      find.text('could not save your changes, try again.'),
      findsOneWidget,
    );
    expect(
      container.read(profileProvider).value?.profile?.displayText,
      isNot(contains('a rewritten')),
    );
  });

  testWidgets(
    'editing a taste thread reaches the api with the lists and version, and leaves edit mode',
    (tester) async {
      final api = _CapturingEdit();
      final container = await _pump(tester, api: api, withProfile: true);
      await pumpFor(tester, const Duration(milliseconds: 800));
      final versionBefore =
          container.read(profileProvider).value!.profile!.version;

      await tester.tap(find.text('edit profile'));
      await pumpFor(tester, const Duration(milliseconds: 400));

      // TextField 0 is the prose; the taste threads follow, genres first.
      await tester.enterText(find.byType(TextField).at(1), 'indie, ambient');
      await tester.tap(find.text('done'));
      await pumpFor(tester, const Duration(milliseconds: 400));

      expect(api.genresSent, ['indie', 'ambient']);
      expect(api.versionSent, versionBefore);
      expect(find.text('edit profile'), findsOneWidget);
      expect(find.text('could not save your changes, try again.'), findsNothing);
    },
  );

  testWidgets(
    'a 422 unknown_terms keeps edit mode and names the term under its field',
    (tester) async {
      await _pump(tester, api: FakeApi(), withProfile: true);
      await pumpFor(tester, const Duration(milliseconds: 800));

      await tester.tap(find.text('edit profile'));
      await pumpFor(tester, const Duration(milliseconds: 400));

      await tester.enterText(find.byType(TextField).at(1), 'indie, seapunk');
      await tester.tap(find.text('done'));
      await pumpFor(tester, const Duration(milliseconds: 400));

      expect(find.text('done'), findsOneWidget);
      expect(find.text('not in the vocabulary: seapunk'), findsOneWidget);
    },
  );

  testWidgets(
    'a 409 version_conflict keeps edit mode and shows the conflict message',
    (tester) async {
      final api = _ConflictEditWithRemoteDisplayChange();
      await _pump(tester, api: api, withProfile: true);
      await pumpFor(tester, const Duration(milliseconds: 800));

      await tester.tap(find.text('edit profile'));
      await pumpFor(tester, const Duration(milliseconds: 400));

      await tester.enterText(
        find.byType(TextField).at(0),
        'a locally typed opening line',
      );
      await tester.enterText(find.byType(TextField).at(1), 'indie, ambient');
      await tester.tap(find.text('done'));
      await pumpFor(tester, const Duration(milliseconds: 400));

      expect(find.text('done'), findsOneWidget);
      expect(
        find.text('this profile changed elsewhere, reload before saving.'),
        findsOneWidget,
      );
      // The stale draft is replaced by the reloaded profile's genres, not what was typed.
      final genresField = tester.widget<TextField>(find.byType(TextField).at(1));
      expect(genresField.controller!.text, isNot(contains('ambient')));
      expect(
        genresField.controller!.text,
        contains('indie, alternative, soul'),
      );
      // The prose save landed before the conflict; a concurrent edit changed
      // it again server-side, and the reset must reflect that, not the stale draft.
      final proseField = tester.widget<TextField>(find.byType(TextField).at(0));
      expect(
        proseField.controller!.text,
        isNot(contains('a locally typed opening line')),
      );
      expect(
        proseField.controller!.text,
        contains(_ConflictEditWithRemoteDisplayChange.remoteDisplayText),
      );
    },
  );
}

/// A minimal /profile/detail + /setup router, sidestepping the splash flow entirely.
Future<ProviderContainer> _pump(
  WidgetTester tester, {
  required SonoraApi api,
  bool withProfile = false,
}) async {
  if (withProfile) (api as FakeApi).profile = sampleProfile;
  final container = ProviderContainer(
    overrides: [await mockPrefsOverride(), apiProvider.overrideWithValue(api)],
  );
  addTearDown(container.dispose);
  if (withProfile) await container.read(profileProvider.future);
  final router = GoRouter(
    initialLocation: '/profile/detail',
    routes: [
      GoRoute(
        path: '/profile/detail',
        builder: (context, state) => const ProfileDetailScreen(),
      ),
      GoRoute(path: '/setup', builder: (context, state) => const SetupScreen()),
    ],
  );
  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: sonoraTestRouterApp(router),
    ),
  );
  return container;
}

class _FailingEdit extends FakeApi {
  @override
  Future<EditResult> editProfile({
    String? displayText,
    String? preferredCatalog,
    String? language,
    List<String>? genres,
    List<String>? instruments,
    List<String>? artistsCore,
    List<String>? avoid,
    int? expectedVersion,
  }) {
    throw const ApiError(500, 'something went wrong.');
  }
}

/// Records the args of the taste-list edit call, then delegates to the mock.
class _CapturingEdit extends FakeApi {
  List<String>? genresSent;
  int? versionSent;

  @override
  Future<EditResult> editProfile({
    String? displayText,
    String? preferredCatalog,
    String? language,
    List<String>? genres,
    List<String>? instruments,
    List<String>? artistsCore,
    List<String>? avoid,
    int? expectedVersion,
  }) {
    if (genres != null) {
      genresSent = genres;
      versionSent = expectedVersion;
    }
    return super.editProfile(
      displayText: displayText,
      preferredCatalog: preferredCatalog,
      language: language,
      genres: genres,
      instruments: instruments,
      artistsCore: artistsCore,
      avoid: avoid,
      expectedVersion: expectedVersion,
    );
  }
}

/// Rejects a taste-list edit with the version-conflict code, simulating a
/// concurrent display-text edit landing on the server first.
class _ConflictEditWithRemoteDisplayChange extends FakeApi {
  static const remoteDisplayText = 'someone else rewrote this line first.';
  bool _conflicted = false;

  @override
  Future<MeResult> me() async {
    final result = await super.me();
    final profile = result.profile;
    if (_conflicted && profile != null) {
      return MeResult(
        profile: profile.copyWith(displayText: remoteDisplayText),
      );
    }
    return result;
  }

  @override
  Future<EditResult> editProfile({
    String? displayText,
    String? preferredCatalog,
    String? language,
    List<String>? genres,
    List<String>? instruments,
    List<String>? artistsCore,
    List<String>? avoid,
    int? expectedVersion,
  }) {
    if (genres != null || instruments != null || artistsCore != null || avoid != null) {
      _conflicted = true;
      throw const ApiError(
        409,
        'this profile changed somewhere else.',
        code: 'version_conflict',
      );
    }
    return super.editProfile(
      displayText: displayText,
      preferredCatalog: preferredCatalog,
      language: language,
    );
  }
}
