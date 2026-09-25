import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:sonora/api/models/auth_user.dart';
import 'package:sonora/api/models/generation_job.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/app/app.dart';
import 'package:sonora/app/router.dart';
import 'package:sonora/features/review/review_screen.dart';
import 'package:sonora/features/setup/generating_screen.dart';
import 'package:sonora/features/setup/setup_screen.dart';
import 'package:sonora/state/api_provider.dart';

import '../support/fake_api.dart';
import '../support/fonts.dart';
import '../support/prefs.dart';

const _user = AuthUser(email: 'a@b.com');

const _profile = Profile(
  displayText: 'v1',
  tasteFeatures: TasteFeatures(genres: ['jazz']),
  version: 1,
  preferredCatalog: 'spotify',
);

void main() {
  testWidgets(
    'setup submit reaches generating then review through the real router',
    (tester) async {
      await _submitSetup(tester);

      // Run past the first poll: every profileProvider state on the way fires
      // the router's refreshListenable, which must leave the finished steps up.
      for (var i = 0; i < 20; i++) {
        await tester.pump(const Duration(milliseconds: 100));
      }
      expect(find.byType(GeneratingScreen), findsOneWidget);
      expect(find.byType(ReviewScreen), findsNothing);

      // Android back is held while the finished steps play out.
      await tester.binding.handlePopRoute();
      await tester.pump(const Duration(milliseconds: 500));
      expect(find.byType(GeneratingScreen), findsOneWidget);

      // Then past the finished steps' hold.
      for (var i = 0; i < 40; i++) {
        await tester.pump(const Duration(milliseconds: 100));
      }

      expect(tester.takeException(), isNull);
      expect(find.byType(ReviewScreen), findsOneWidget);
    },
  );

  testWidgets('a job finishing after backing out to setup still opens review', (
    tester,
  ) async {
    final router = await _submitSetup(tester);

    router.pop();
    await tester.pump(const Duration(milliseconds: 500));
    expect(find.byType(SetupScreen), findsOneWidget);

    for (var i = 0; i < 20; i++) {
      await tester.pump(const Duration(milliseconds: 100));
    }

    expect(find.byType(ReviewScreen), findsOneWidget);
  });
}

/// Signs in with no profile, submits a description and lands on /generating;
/// the job succeeds on its first poll.
Future<GoRouter> _submitSetup(WidgetTester tester) async {
  await loadDmSans(tester);
  tester.view.physicalSize = const Size(1080, 2400);
  tester.view.devicePixelRatio = 2.77;
  addTearDown(tester.view.reset);

  final api = FakeApi()
    ..user = _user
    ..jobPolls = const [
      GenerationJob(
        status: GenerationStatus.succeeded,
        source: GenerationSource.description,
        profile: _profile,
      ),
    ];
  final container = ProviderContainer(
    overrides: [
      await mockPrefsOverride({'sonora_token': 'tok123'}),
      apiProvider.overrideWithValue(api),
    ],
  );
  addTearDown(container.dispose);
  final router = container.read(routerProvider);

  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: SonoraApp(router: router, themeMode: ThemeMode.light),
    ),
  );
  // Auth resolves, then the profile-less redirect to /setup settles.
  router.go('/setup');
  await tester.pump();
  await tester.pump();

  await tester.enterText(
    find.byType(TextField),
    'i love strong basslines, unusual samples and expressive vocals.',
  );
  await tester.pump();
  await tester.tap(find.text('build my profile'));
  await tester.pump();
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 500));

  expect(find.byType(GeneratingScreen), findsOneWidget);
  return router;
}
