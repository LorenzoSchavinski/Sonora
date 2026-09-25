import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../api/api_error.dart';
import '../api/models/auth_user.dart';
import '../api/sonora_api.dart';
import 'api_provider.dart';
import 'generation_job_store.dart';
import 'login_generation_provider.dart';
import 'shared_preferences_provider.dart';

class AuthState {
  const AuthState({this.signedIn = false, this.email, this.offline = false});

  final bool signedIn;
  final String? email;

  /// The stored session could not be checked; the next api call settles it.
  final bool offline;
}

/// Carries no message: the screen that catches it resolves the localized copy.
class InvalidEmail implements Exception {
  const InvalidEmail();
}

final authProvider = AsyncNotifierProvider<AuthController, AuthState>(
  AuthController.new,
);

class AuthController extends AsyncNotifier<AuthState> {
  static final _emailFormat = RegExp(r'.+@.+\..+');

  SonoraApi get _api => ref.read(apiProvider);

  @override
  Future<AuthState> build() async {
    ref.listen(
      tokenRejectionsProvider,
      (_, _) => unawaited(_signedOutRemotely()),
    );
    final token = await ref.read(sessionStoreProvider).read();
    if (token == null) return const AuthState();
    try {
      final user = await _api.authMe();
      return AuthState(signedIn: true, email: user.email);
    } on ApiError catch (error) {
      if (error.kind == ApiErrorKind.unauthenticated) {
        await ref.read(sessionStoreProvider).clear();
        await clearStoredGenerationJob(ref.read(sharedPreferencesProvider));
        return const AuthState();
      }
      // Inconclusive: keep the token and let the next call decide.
      return const AuthState(signedIn: true, offline: true);
    }
  }

  Future<void> signIn(String email, String password) async {
    if (!_emailFormat.hasMatch(email)) throw const InvalidEmail();
    _enter(await _api.login(email, password));
  }

  Future<void> register(String email, String password) async {
    if (!_emailFormat.hasMatch(email)) throw const InvalidEmail();
    _enter(await _api.register(email, password));
  }

  Future<void> logout() async {
    await _api.logout();
    await _leave();
  }

  /// The api cleared the token on a 401; only the local state is left to drop.
  Future<void> _signedOutRemotely() async {
    if (state.value?.signedIn != true) return;
    await _leave();
  }

  void _enter(AuthUser user) {
    ref.read(loginGenerationProvider.notifier).bump();
    state = AsyncValue.data(AuthState(signedIn: true, email: user.email));
  }

  Future<void> _leave() async {
    ref.read(loginGenerationProvider.notifier).bump();
    state = const AsyncValue.data(AuthState());
    await clearStoredGenerationJob(ref.read(sharedPreferencesProvider));
  }
}
