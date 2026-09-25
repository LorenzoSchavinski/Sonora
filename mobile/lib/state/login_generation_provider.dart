import 'package:flutter_riverpod/flutter_riverpod.dart';

/// Bumped on every sign in and sign out: per-account controllers watch it to
/// rebuild, and in-flight work compares it to drop an old session's result.
final loginGenerationProvider = NotifierProvider<LoginGeneration, int>(
  LoginGeneration.new,
);

class LoginGeneration extends Notifier<int> {
  @override
  int build() => 0;

  void bump() => state++;
}
