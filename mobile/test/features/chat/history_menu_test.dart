import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/models/conversation.dart';
import 'package:sonora/features/chat/widgets/history_menu.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/clock_provider.dart';

import '../../support/fake_api.dart';
import '../../support/pump_app.dart';

final _now = DateTime.utc(2026, 1, 2, 12);

void main() {
  testWidgets('a row reads its title and age, an untitled chat its name', (
    tester,
  ) async {
    final container = ProviderContainer(
      overrides: [
        apiProvider.overrideWithValue(
          FakeApi()
            ..conversations = [
              ConversationSummary(
                id: 4,
                title: 'late night jazz',
                updatedAt: _now.subtract(const Duration(hours: 3)),
              ),
              ConversationSummary(
                id: 5,
                title: null,
                updatedAt: _now.subtract(const Duration(days: 2)),
              ),
              // Straight off the wire: an offsetless stamp is utc, not local.
              ConversationSummary.fromJson(const {
                'id': 6,
                'title': 'wire stamp',
                'updated_at': '2026-01-02T07:00:00',
              }),
            ],
        ),
        clockProvider.overrideWithValue(() => _now),
      ],
    );
    addTearDown(container.dispose);
    final picked = <int>[];

    await pumpApp(
      tester,
      HistoryMenu(onSelected: picked.add),
      container: container,
    );
    await tester.pumpAndSettle();

    expect(find.text('late night jazz'), findsOneWidget);
    expect(find.text('3h ago'), findsOneWidget);
    expect(find.text('new chat'), findsOneWidget);
    expect(find.text('2d ago'), findsOneWidget);
    expect(find.text('5h ago'), findsOneWidget);

    await tester.tap(find.text('late night jazz'));

    expect(picked, [4]);
  });
}
