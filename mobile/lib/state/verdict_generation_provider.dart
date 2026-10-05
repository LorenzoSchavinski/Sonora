import 'package:flutter_riverpod/flutter_riverpod.dart';

/// Bumped by every library verdict write, so chat knows its stored verdicts
/// may have moved under the open transcript.
final verdictGenerationProvider = NotifierProvider<VerdictGeneration, int>(
  VerdictGeneration.new,
);

class VerdictGeneration extends Notifier<int> {
  @override
  int build() => 0;

  void bump() => state++;
}
