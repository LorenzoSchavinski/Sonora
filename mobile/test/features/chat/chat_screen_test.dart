import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sonora/api/models/chat_reply.dart';
import 'package:sonora/api/models/proposal.dart';
import 'package:sonora/features/chat/chat_screen.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/chat_controller.dart';

import '../../support/fake_api.dart';
import '../../support/pump_app.dart';

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  testWidgets(
    'the composer re-enables after a rejected proposal, even though the '
    'transcript length does not change',
    (tester) async {
      final api = FakeApi(
        reply: const ChatReply(
          items: [],
          summary: 'got it',
          conversationId: 1,
          proposal: Proposal(id: 1, summary: 'less jazz fusion'),
        ),
      );
      final container = ProviderContainer(
        overrides: [apiProvider.overrideWithValue(api)],
      );
      addTearDown(container.dispose);

      await pumpApp(tester, const ChatScreen(), container: container);

      await container.read(chatProvider.notifier).send('less jazz fusion');
      await tester.pump();

      expect(tester.widget<TextField>(find.byType(TextField)).enabled, isFalse);

      await tester.tap(find.text('reject'));
      await tester.pump();

      expect(tester.widget<TextField>(find.byType(TextField)).enabled, isTrue);
    },
  );
}
