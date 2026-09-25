import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/models/rewrite.dart';
import 'package:sonora/api/sonora_api.dart';
import 'package:sonora/features/profile/widgets/profile_editor.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/profile_controller.dart';
import 'package:sonora/widgets/buttons/primary_button.dart';
import 'package:sonora/widgets/fields/growing_field.dart';

import '../../support/fake_api.dart';
import '../../support/prefs.dart';
import '../../support/pump_app.dart';

void main() {
  testWidgets('switching modes with a focused field does not crash', (
    tester,
  ) async {
    await _openEditor(tester);

    // Focus the simple field, then leave it focused (no explicit unfocus).
    await tester.tap(find.byType(TextField).first);
    await tester.pump();

    await tester.tap(find.text('ADVANCED'));
    await tester.pumpAndSettle();

    // Advanced mode builds a fresh field subtree, separate from the simple one.
    await tester.tap(find.byType(TextField).first);
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
  });

  testWidgets('a rejected term is named under the field that holds it', (
    tester,
  ) async {
    _phoneSized(tester);
    await _openEditor(tester);

    await tester.tap(find.text('ADVANCED'));
    await tester.pumpAndSettle();
    final genres = find.byType(GrowingField).first;
    await tester.ensureVisible(genres);
    await tester.enterText(
      find.descendant(of: genres, matching: find.byType(TextField)),
      'indie, seapunk',
    );
    // Focusing the field auto-scrolls it into view; settle that before
    // scrolling to save, or the deferred auto-scroll undoes ensureVisible.
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.text('save'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('save'));
    await tester.pumpAndSettle();

    // The sheet stays open, with the term on the field the user typed it in.
    expect(find.text('edit your profile'), findsOneWidget);
    expect(
      tester.widget<GrowingField>(genres).error,
      'not in the vocabulary: seapunk',
    );
    expect(
      tester.widget<GrowingField>(find.byType(GrowingField).at(1)).error,
      isNull,
    );
  });

  testWidgets(
    'a 409 version_conflict replaces the draft with the reloaded profile',
    (tester) async {
      _phoneSized(tester);
      final api = _ConflictEdit()..profile = sampleProfile;
      final container = ProviderContainer(
        overrides: [
          await mockPrefsOverride(),
          apiProvider.overrideWithValue(api),
        ],
      );
      addTearDown(container.dispose);
      await container.read(profileProvider.future);

      await pumpApp(tester, const _EditorLauncher(), container: container);
      await tester.tap(find.text('open'));
      await tester.pumpAndSettle();

      await tester.tap(find.text('ADVANCED'));
      await tester.pumpAndSettle();
      final genres = find.byType(GrowingField).first;
      await tester.ensureVisible(genres);
      await tester.enterText(
        find.descendant(of: genres, matching: find.byType(TextField)),
        'indie, ambient',
      );
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('save'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('save'));
      await tester.pumpAndSettle();

      // The sheet stays open, the draft is replaced, and the conflict is named.
      expect(find.text('edit your profile'), findsOneWidget);
      expect(
        find.text('this profile changed elsewhere, reload before saving.'),
        findsOneWidget,
      );
      final controller = tester.widget<GrowingField>(genres).controller;
      expect(controller.text, isNot(contains('ambient')));
      expect(controller.text, contains('indie, alternative, soul'));
    },
  );

  testWidgets('a second save tap while the first is in flight is ignored', (
    tester,
  ) async {
    _phoneSized(tester);
    final api = _SlowEdit()..profile = sampleProfile;
    final container = ProviderContainer(
      overrides: [await mockPrefsOverride(), apiProvider.overrideWithValue(api)],
    );
    addTearDown(container.dispose);
    await container.read(profileProvider.future);

    await pumpApp(tester, const _EditorLauncher(), container: container);

    await tester.tap(find.text('open'));
    await tester.pumpAndSettle();

    final save = find.byType(PrimaryButton);
    await tester.ensureVisible(save);
    await tester.pumpAndSettle();
    await tester.tap(save);
    await tester.pump();

    expect(find.byType(CircularProgressIndicator), findsOneWidget);
    expect(find.text('save'), findsNothing);

    await tester.tap(save);
    await tester.pump();
    expect(api.editCalls, 1);

    api.release();
    await tester.pumpAndSettle();

    // The sheet closes only once the save the first tap started has landed.
    expect(find.text('edit your profile'), findsNothing);
  });
}

const _saved = Profile(
  displayText: 'a rewritten opening line',
  tasteFeatures: TasteFeatures(),
  version: 2,
  preferredCatalog: 'spotify',
);

void _phoneSized(WidgetTester tester) {
  tester.view.physicalSize = const Size(1080, 2400);
  tester.view.devicePixelRatio = 2.77;
  addTearDown(tester.view.reset);
}

/// Generates the mock profile, then opens the editor sheet over it.
Future<ProviderContainer> _openEditor(WidgetTester tester) async {
  final api = FakeApi()..profile = sampleProfile;
  final container = ProviderContainer(
    overrides: [await mockPrefsOverride(), apiProvider.overrideWithValue(api)],
  );
  addTearDown(container.dispose);
  await container.read(profileProvider.future);

  await pumpApp(tester, const _EditorLauncher(), container: container);
  await tester.tap(find.text('open'));
  await tester.pumpAndSettle();
  return container;
}

/// An api whose profile edit hangs until released, holding a save in flight.
class _SlowEdit extends FakeApi {
  final _pending = Completer<EditResult>();
  int editCalls = 0;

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
    editCalls++;
    return _pending.future;
  }

  void release() => _pending.complete(
    const EditResult(profile: _saved, rewrite: RewriteFields.none),
  );
}

/// Rejects any taste-list edit with the version-conflict code.
class _ConflictEdit extends FakeApi {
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

/// A button whose only job is to open the editor sheet from a real context.
class _EditorLauncher extends ConsumerWidget {
  const _EditorLauncher();

  @override
  Widget build(BuildContext context, WidgetRef ref) => Scaffold(
    body: Center(
      child: ElevatedButton(
        onPressed: () => showProfileEditor(context, ref),
        child: const Text('open'),
      ),
    ),
  );
}
