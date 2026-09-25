import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/chat_reply.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/models/proposal.dart';
import 'package:sonora/features/chat/widgets/proposal_card.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/chat_controller.dart';
import 'package:sonora/state/chat_entry.dart';
import 'package:sonora/widgets/fields/growing_field.dart';

import '../../support/fake_api.dart';
import '../../support/fonts.dart';
import '../../support/pump_app.dart';

const _diff = Proposal(
  id: 1,
  summary: 'the backend blob',
  added: ['Core identity: pagode and samba.'],
  removed: ['Avoids: pagode.'],
  features: {
    'genres': FeatureMoves(add: ['pagode']),
    'avoid': FeatureMoves(remove: ['Pagode']),
  },
);

void main() {
  testWidgets('renders the diff lines instead of the summary, removed struck through', (
    tester,
  ) async {
    await tester.pumpWidget(
      ProviderScope(
        child: sonoraTestApp(
          Scaffold(
            body: ProposalCard(
              entry: ProposalEntry(proposal: _diff, summary: _diff.summary),
            ),
          ),
        ),
      ),
    );

    expect(find.text('− Avoids: pagode.'), findsOneWidget);
    expect(find.text('+ Core identity: pagode and samba.'), findsOneWidget);
    expect(find.text('+ genres: pagode'), findsOneWidget);
    expect(find.text('− avoid: Pagode'), findsOneWidget);
    expect(find.text('the backend blob'), findsNothing);

    final removed = tester.widget<Text>(find.text('− Avoids: pagode.'));
    final added = tester.widget<Text>(find.text('+ genres: pagode'));
    expect(removed.style?.decoration, TextDecoration.lineThrough);
    expect(added.style?.decoration, isNull);
  });

  testWidgets('accept/reject labels never ellipsize at 360dp width', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    await loadDmSans(tester);

    await tester.pumpWidget(
      ProviderScope(
        child: sonoraTestApp(
          Scaffold(
            body: ProposalCard(
              entry: ProposalEntry(proposal: _diff, summary: _diff.summary),
            ),
          ),
          locale: const Locale('pt'),
        ),
      ),
    );
    await tester.pumpAndSettle();

    for (final label in ['aceitar', 'recusar']) {
      final style = tester.widget<Text>(find.text(label)).style!;
      final painter = TextPainter(
        text: TextSpan(text: label, style: style),
        textDirection: TextDirection.ltr,
      )..layout();
      final rendered = tester.getSize(find.text(label));
      expect(
        rendered.width,
        greaterThanOrEqualTo(painter.width - 0.5),
        reason: '"$label" got ellipsized instead of rendering in full',
      );
    }
  });

  testWidgets('a proposal with no lines falls back to its summary', (
    tester,
  ) async {
    const proposal = Proposal(id: 2, summary: 'less jazz fusion');

    await tester.pumpWidget(
      ProviderScope(
        child: sonoraTestApp(
          Scaffold(
            body: ProposalCard(
              entry: ProposalEntry(
                proposal: proposal,
                summary: proposal.summary,
              ),
            ),
          ),
        ),
      ),
    );

    expect(find.text('less jazz fusion'), findsOneWidget);
  });

  testWidgets(
    'an edit sends only the changed lists, stays open on unknown terms, and '
    'the card reads accepted with your edits',
    (tester) async {
      tester.view.physicalSize = const Size(1080, 2400);
      tester.view.devicePixelRatio = 2.77;
      addTearDown(tester.view.reset);
      final api =
          FakeApi(
              reply: const ChatReply(
                items: [],
                summary: 'ok',
                conversationId: 1,
                proposal: Proposal(
                  id: 1,
                  summary: 'more ambient',
                  proposed: ProposedProfile(
                    displayText: 'Core identity: indie.',
                    features: TasteFeatures(
                      genres: ['indie'],
                      artistsCore: ['tyler, the creator'],
                    ),
                  ),
                ),
              ),
            )
            ..profile = sampleProfile
            ..confirmError = const ApiError(
              422,
              'some of those terms are not in the vocabulary.',
              code: 'unknown_terms',
              terms: ['seapunk'],
            );
      final container = ProviderContainer(
        overrides: [apiProvider.overrideWithValue(api)],
      );
      addTearDown(container.dispose);
      await pumpApp(tester, const _LiveProposal(), container: container);
      await container.read(chatProvider.notifier).send('more ambient');
      await tester.pump();

      await tester.tap(find.text('edit'));
      await tester.pumpAndSettle();
      final genres = find.byType(GrowingField).first;
      final genresInput = find.descendant(
        of: genres,
        matching: find.byType(TextField),
      );
      Future<void> saveGenres(String typed) async {
        await tester.enterText(genresInput, typed);
        await tester.pumpAndSettle();
        await tester.ensureVisible(find.text('save and accept'));
        await tester.pumpAndSettle();
        await tester.tap(find.text('save and accept'));
        await tester.pumpAndSettle();
      }

      await saveGenres('indie, seapunk');

      expect(find.text('edit the suggestion'), findsOneWidget);
      expect(
        tester.widget<GrowingField>(genres).error,
        'not in the vocabulary: seapunk',
      );

      api.confirmError = null;
      await saveGenres('indie, ambient');

      // The untouched artists list, comma inside a name, is not re-sent.
      expect(find.text('edit the suggestion'), findsNothing);
      expect(api.lastEdited?.toJson(), {
        'genres': ['indie', 'ambient'],
      });
      expect(find.text('accepted with your edits'), findsOneWidget);
    },
  );
}

/// The chat's proposal card, rebuilt from live state like the transcript does.
class _LiveProposal extends ConsumerWidget {
  const _LiveProposal();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final entry = ref
        .watch(chatProvider)
        .entries
        .whereType<ProposalEntry>()
        .firstOrNull;
    return Scaffold(
      body: entry == null ? const SizedBox() : ProposalCard(entry: entry),
    );
  }
}
