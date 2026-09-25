import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:sonora/features/setup/setup_screen.dart';
import 'package:sonora/state/generate_request_provider.dart';

import '../../support/pump_app.dart';

void main() {
  testWidgets('the playlist field accepts the links the importer reads and rejects the rest', (
    tester,
  ) async {
    for (final (url, accepted) in const [
      ('https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M', true),
      ('https://spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M', true),
      ('https://music.youtube.com/playlist?list=PLpQZFmpjGSY', true),
      ('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLpQZFmpjGSY', true),
      ('https://www.deezer.com/en/playlist/1479458715', true),
      ('https://deezer.com/playlist/1479458715', true),
      ('https://link.deezer.com/s/30Ux5dLbnPGYnbkOBmJ', true),
      ('https://www.youtube.com/watch?v=dQw4w9WgXcQ', false),
    ]) {
      await _pump(tester);
      expect(await _submitUrl(tester, url), accepted, reason: url);
    }
  });

  testWidgets('tapping build my profile twice only navigates once', (
    tester,
  ) async {
    var pushes = 0;
    await _pump(tester, onGeneratingBuilt: () => pushes++);

    await tester.enterText(
      find.byType(TextField),
      'strong basslines, unusual samples and expressive vocals',
    );
    await tester.pump();

    await tester.tap(find.text('build my profile'));
    await tester.tap(find.text('build my profile'));
    await tester.pump();

    expect(pushes, 1);
  });

  testWidgets('build my profile works again after leaving generating', (
    tester,
  ) async {
    final router = await _pump(tester);
    final container = ProviderScope.containerOf(
      tester.element(find.byType(SetupScreen)),
    );
    const description =
        'strong basslines, unusual samples and expressive vocals';

    await tester.enterText(find.byType(TextField), description);
    await tester.tap(find.text('build my profile'));
    await tester.pump(const Duration(milliseconds: 500));
    // What /generating does once mounted, then its failure screen's retry.
    container.read(generateRequestProvider.notifier).state = null;
    router.go('/setup');
    await tester.pump(const Duration(milliseconds: 500));

    await tester.enterText(find.byType(TextField), description);
    await tester.tap(find.text('build my profile'));
    await tester.pump(const Duration(milliseconds: 500));

    expect(router.state.uri.path, '/generating');
  });
}

/// Submits [url] on the import tab; true when it passed link validation.
/// A rejected link leaves the field focused, so the cursor keeps blinking and
/// pumpAndSettle never quiets down; a bounded pump stands in instead.
Future<bool> _submitUrl(WidgetTester tester, String url) async {
  await tester.tap(find.text('import a playlist'));
  await tester.pump();
  await tester.enterText(find.byType(TextField), url);
  await tester.tap(find.text('build my profile'));
  await tester.pump(const Duration(milliseconds: 500));
  return find
      .text('paste a spotify or youtube playlist link')
      .evaluate()
      .isEmpty;
}

Future<GoRouter> _pump(
  WidgetTester tester, {
  VoidCallback? onGeneratingBuilt,
  Size size = const Size(390, 900),
}) async {
  final router = GoRouter(
    initialLocation: '/setup',
    routes: [
      GoRoute(path: '/setup', builder: (context, state) => const SetupScreen()),
      GoRoute(
        path: '/generating',
        builder: (context, state) {
          onGeneratingBuilt?.call();
          return const SizedBox.shrink();
        },
      ),
    ],
  );
  // A phone tall enough that describe mode already fits with a keyboard open;
  // import mode must match that, not overflow on its own.
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  // A fresh key forces a full remount, so a leftover generateRequestProvider
  // value from a prior pump in the same test can't short-circuit this one.
  await tester.pumpWidget(
    ProviderScope(key: UniqueKey(), child: sonoraTestRouterApp(router)),
  );
  return router;
}
