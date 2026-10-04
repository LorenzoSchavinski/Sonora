import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/auth_user.dart';
import 'package:sonora/api/session_store.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/auth_controller.dart';
import 'package:sonora/state/login_generation_provider.dart';
import 'package:sonora/state/shared_preferences_provider.dart';

import '../support/fake_api.dart';
import '../support/prefs.dart';

const _user = AuthUser(email: 'a@b.com');

void main() {
  test('a stored token that authMe rejects as unauthenticated signs the state out', () async {
    final api = FakeApi()
      ..authError = const ApiError(401, null, kind: ApiErrorKind.unauthenticated);
    final container = ProviderContainer(
      overrides: [
        await mockPrefsOverride({SessionStore.tokenKey: 'tok123'}),
        apiProvider.overrideWithValue(api),
      ],
    );
    addTearDown(container.dispose);

    final state = await container.read(authProvider.future);

    expect(state.signedIn, isFalse);
  });

  test('a stored token that authMe cannot reach because of an outage stays signed in offline', () async {
    final api = FakeApi()
      ..authError = const ApiError(0, null, kind: ApiErrorKind.offline);
    final container = ProviderContainer(
      overrides: [
        await mockPrefsOverride({SessionStore.tokenKey: 'tok123'}),
        apiProvider.overrideWithValue(api),
      ],
    );
    addTearDown(container.dispose);

    final state = await container.read(authProvider.future);

    expect(state.signedIn, isTrue);
    expect(state.offline, isTrue);
  });

  test('signIn calls the api, signs in, and bumps the login generation', () async {
    final api = FakeApi()..user = _user;
    final container = ProviderContainer(
      overrides: [await mockPrefsOverride(), apiProvider.overrideWithValue(api)],
    );
    addTearDown(container.dispose);
    await container.read(authProvider.future);
    final before = container.read(loginGenerationProvider);

    await container.read(authProvider.notifier).signIn('a@b.com', 'password1');

    expect(api.loginCalls, 1);
    final state = container.read(authProvider).value!;
    expect(state.signedIn, isTrue);
    expect(state.email, 'a@b.com');
    expect(container.read(loginGenerationProvider), greaterThan(before));
  });

  test('logout calls the api, signs out, and bumps the login generation', () async {
    final api = FakeApi()..user = _user;
    final container = ProviderContainer(
      overrides: [
        await mockPrefsOverride({
          SessionStore.tokenKey: 'tok123',
          'generation_job_id': 'job-x',
        }),
        apiProvider.overrideWithValue(api),
      ],
    );
    addTearDown(container.dispose);
    await container.read(authProvider.future);
    final before = container.read(loginGenerationProvider);

    await container.read(authProvider.notifier).logout();

    expect(api.logoutCalls, 1);
    final state = container.read(authProvider).value!;
    expect(state.signedIn, isFalse);
    expect(container.read(loginGenerationProvider), greaterThan(before));
    expect(
      container.read(sharedPreferencesProvider).getString('generation_job_id'),
      isNull,
    );
  });

  test('a token rejection from the api signs the session out and bumps the login generation', () async {
    final api = FakeApi()..user = _user;
    final container = ProviderContainer(
      overrides: [
        await mockPrefsOverride({SessionStore.tokenKey: 'tok123'}),
        apiProvider.overrideWithValue(api),
      ],
    );
    addTearDown(container.dispose);
    final state = await container.read(authProvider.future);
    expect(state.signedIn, isTrue);
    final before = container.read(loginGenerationProvider);

    container.read(tokenRejectionsProvider.notifier).record();
    await Future<void>.delayed(Duration.zero);

    final after = container.read(authProvider).value!;
    expect(after.signedIn, isFalse);
    expect(container.read(loginGenerationProvider), greaterThan(before));
  });
}
