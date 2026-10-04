import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/auth_user.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/sonora_api.dart';
import 'package:sonora/app/app.dart';
import 'package:sonora/app/router.dart';
import 'package:sonora/features/chat/chat_screen.dart';
import 'package:sonora/features/login/login_screen.dart';
import 'package:sonora/features/setup/setup_screen.dart';
import 'package:sonora/state/api_provider.dart';

import '../support/fake_api.dart';
import '../support/prefs.dart';

const _user = AuthUser(email: 'a@b.com');

/// Fails every profile fetch, unlike [FakeApi.failMeOnce] which recovers.
class _AlwaysFailsMeApi extends FakeApi {
  @override
  Future<MeResult> me() async =>
      throw const ApiError(0, null, kind: ApiErrorKind.offline);
}

const _profile = Profile(
  displayText: 'v1',
  tasteFeatures: TasteFeatures(genres: ['jazz']),
  version: 1,
  preferredCatalog: 'spotify',
);

void main() {
  testWidgets('signed out and off the auth screens lands back on login', (
    tester,
  ) async {
    final router = await _pump(tester, FakeApi());

    router.go('/chat');
    await tester.pump();
    await tester.pump();

    expect(find.byType(LoginScreen), findsOneWidget);
  });

  testWidgets('signed in with no profile is redirected from chat to setup', (
    tester,
  ) async {
    final api = FakeApi()..user = _user;
    final router = await _pump(
      tester,
      api,
      prefs: {'sonora_token': 'tok123'},
    );

    router.go('/chat');
    await tester.pump();
    await tester.pump();

    expect(find.byType(SetupScreen), findsOneWidget);
  });

  testWidgets('signed in with a profile is redirected from login to chat', (
    tester,
  ) async {
    final api = FakeApi()
      ..user = _user
      ..profile = _profile;
    final router = await _pump(
      tester,
      api,
      prefs: {'sonora_token': 'tok123'},
    );

    router.go('/login');
    await tester.pump();
    await tester.pump();

    expect(find.byType(ChatScreen), findsOneWidget);
  });

  testWidgets(
    'signed in with a failed profile fetch is redirected from login to chat',
    (tester) async {
      final api = _AlwaysFailsMeApi()..user = _user;
      final router = await _pump(
        tester,
        api,
        prefs: {'sonora_token': 'tok123'},
      );

      router.go('/login');
      await tester.pump();
      await tester.pump();

      expect(find.byType(ChatScreen), findsOneWidget);
    },
  );
}

Future<GoRouter> _pump(
  WidgetTester tester,
  FakeApi api, {
  Map<String, Object> prefs = const {},
}) async {
  final container = ProviderContainer(
    overrides: [
      await mockPrefsOverride(prefs),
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
  // Two pumps: the auth build's async me()/authMe() resolves, then the
  // redirect that reacts to it settles.
  await tester.pump();
  await tester.pump();

  return router;
}
