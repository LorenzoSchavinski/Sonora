import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sonora/api/models/chat_reply.dart';
import 'package:sonora/api/models/turn_stage.dart';
import 'package:sonora/features/chat/chat_screen.dart';
import 'package:sonora/features/chat/widgets/typing_dots.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/chat_controller.dart';
import 'package:sonora/widgets/icons/icons.dart';

import '../../support/fake_api.dart';
import '../../support/pump_app.dart';

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  testWidgets('tapping the typing bubble unfolds the live step', (
    tester,
  ) async {
    final reply = Completer<ChatReply>();
    final api = FakeApi()
      ..pendingRecommend = reply
      ..turnStage = TurnStage.searching;
    final container = ProviderContainer(
      overrides: [apiProvider.overrideWithValue(api)],
    );
    addTearDown(container.dispose);
    final checks = find.byWidgetPredicate(
      (widget) => widget is SonoraIcon && widget.glyph == SonoraGlyph.check,
    );

    await pumpApp(tester, const ChatScreen(), container: container);
    unawaited(container.read(chatProvider.notifier).send('something new'));
    await tester.pump();

    expect(find.text('looking for tracks'), findsNothing);

    await tester.tap(find.byType(TypingDots));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));

    expect(find.text('looking for tracks'), findsOneWidget);
    // Searching is live, so only understanding is checked off.
    expect(checks, findsOneWidget);

    reply.complete(
      const ChatReply(items: [], summary: 'here you go', conversationId: 1),
    );
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));

    expect(find.byType(TypingDots), findsNothing);
  });
}
