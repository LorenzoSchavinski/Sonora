import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/sonora_api.dart';

import 'fake_api.dart';

/// A fake api whose `me()` never resolves, so a screen holds in its loading state.
class HangingApi extends FakeApi {
  @override
  Future<MeResult> me() => Completer<MeResult>().future;
}

/// Pumps in bounded steps, standing in for `pumpAndSettle` against a looping animation.
Future<void> pumpFor(WidgetTester tester, Duration total) async {
  const step = Duration(milliseconds: 100);
  for (var elapsed = Duration.zero; elapsed < total; elapsed += step) {
    await tester.pump(step);
  }
}
