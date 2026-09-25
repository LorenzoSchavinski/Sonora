import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/app/app.dart';
import 'package:sonora/app/router.dart';
import 'package:sonora/features/splash/splash_screen.dart';
import 'package:sonora/state/api_provider.dart';

import '../../support/pump.dart';

void main() {
  testWidgets(
    'tapping skip navigates without waiting for a stalled profile load',
    (tester) async {
      final container = ProviderContainer(
        overrides: [apiProvider.overrideWithValue(HangingApi())],
      );
      addTearDown(container.dispose);
      final router = container.read(routerProvider);

      await tester.pumpWidget(
        UncontrolledProviderScope(
          container: container,
          child: SonoraApp(router: router, themeMode: ThemeMode.light),
        ),
      );
      await tester.pump();

      await tester.tap(find.byType(SplashScreen));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      expect(router.state.uri.path, '/welcome');

      // The hold's own timer keeps running after skip; flush it before teardown.
      await tester.pump(const Duration(seconds: 3));
    },
  );
}
