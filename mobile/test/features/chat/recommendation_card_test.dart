import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sonora/api/models/recommendation.dart';
import 'package:sonora/features/chat/widgets/recommendation_card.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/chat_entry.dart';
import 'package:sonora/state/preview/player.dart';

import '../../support/fake_api.dart';
import '../../support/fake_player.dart';
import '../../support/pump_app.dart';

const _item = Recommendation(
  id: 'x1',
  title: 'song',
  artist: 'artist',
  source: 'spotify',
  reason: 'reason',
  previewUrl: 'https://example.invalid/preview.mp3',
);

Future<FakePlayer> _pumpCard(
  WidgetTester tester, {
  Recommendation item = _item,
}) async {
  final player = FakePlayer();
  final Widget card = RecommendationCard(
    entry: RecommendationEntry(item: item),
  );
  await tester.pumpWidget(
    ProviderScope(
      overrides: [
        apiProvider.overrideWithValue(FakeApi()),
        previewPlayerProvider.overrideWithValue(player),
      ],
      child: sonoraTestApp(Scaffold(body: card)),
    ),
  );
  return player;
}

Future<void> _tapPlay(WidgetTester tester) =>
    tester.tap(find.bySemanticsLabel('play preview'), warnIfMissed: false);

VoidCallback? _playTap(WidgetTester tester) => tester
    .widget<GestureDetector>(
      find.descendant(
        of: find.bySemanticsLabel('play preview'),
        matching: find.byType(GestureDetector),
      ),
    )
    .onTap;

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  testWidgets('a setUrl failure shows the unavailable line and disables play', (
    tester,
  ) async {
    final player = await _pumpCard(tester);
    player.failSetUrl = true;

    await _tapPlay(tester);
    await tester.pump();
    await tester.pump();

    expect(tester.takeException(), isNull);
    expect(find.text('preview unavailable'), findsOneWidget);
    expect(_playTap(tester), isNull);
  });
}
