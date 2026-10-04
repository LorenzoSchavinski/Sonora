import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/features/login/login_screen.dart';
import 'package:sonora/state/api_provider.dart';

import '../../support/fake_api.dart';
import '../../support/prefs.dart';
import '../../support/pump_app.dart';

void main() {
  testWidgets('invalid_credentials from the api surfaces as an inline error', (
    tester,
  ) async {
    final api = FakeApi()
      ..authError = const ApiError(401, null, code: 'invalid_credentials');
    await _pump(tester, api);

    await tester.enterText(find.byType(TextField).at(0), 'a@b.com');
    await tester.enterText(find.byType(TextField).at(1), 'password1');
    await tester.tap(find.text('sign in'));
    await tester.pump();
    await tester.pump();

    expect(api.loginCalls, 1);
    expect(find.text('email or password is wrong'), findsOneWidget);
  });
}

Future<void> _pump(WidgetTester tester, FakeApi api) async {
  final router = GoRouter(
    initialLocation: '/login',
    routes: [
      GoRoute(path: '/login', builder: (context, state) => const LoginScreen()),
    ],
  );
  final container = ProviderContainer(
    overrides: [await mockPrefsOverride(), apiProvider.overrideWithValue(api)],
  );
  addTearDown(container.dispose);
  await tester.pumpWidget(
    UncontrolledProviderScope(
      container: container,
      child: sonoraTestRouterApp(router),
    ),
  );
}
