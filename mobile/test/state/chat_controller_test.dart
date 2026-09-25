import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/chat_reply.dart';
import 'package:sonora/api/models/conversation.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/models/proposal.dart';
import 'package:sonora/api/models/recommendation.dart';
import 'package:sonora/api/models/rewrite.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/chat_controller.dart';
import 'package:sonora/state/chat_entry.dart';
import 'package:sonora/state/preview/controller.dart';
import 'package:sonora/state/preview/player.dart';
import 'package:sonora/state/profile_controller.dart';

import '../support/fake_api.dart';
import '../support/fake_player.dart';

const _profile = Profile(
  displayText: 'v1',
  tasteFeatures: TasteFeatures(),
  version: 1,
  preferredCatalog: 'spotify',
);

const _item = Recommendation(
  id: 'x1',
  title: 'song',
  artist: 'artist',
  source: 'spotify',
  reason: 'reason',
  previewUrl: 'https://example.invalid/preview.mp3',
);

/// Carries the conversation [FakeApi.createConversation] hands out.
const _reply = ChatReply(items: [], summary: 'ok', conversationId: 7);

/// A [FakeApi] seeded with [_profile] and creating conversation id 7, as
/// every test in this file needs.
FakeApi _api({ChatReply reply = _reply}) =>
    FakeApi(reply: reply)
      ..profile = _profile
      ..createConversationId = 7;

/// One stored turn whose proposal ended on [status].
ConversationTranscript _storedTranscript(String status) =>
    ConversationTranscript(
      id: 5,
      messages: [
        ConversationMessage(
          role: MessageRole.user,
          content: 'less jazz fusion',
          createdAt: DateTime.utc(2026, 1, 1, 15, 4),
        ),
        ConversationMessage(
          role: MessageRole.assistant,
          content: 'got it',
          createdAt: DateTime.utc(2026, 1, 1, 15, 4),
          recommendations: const [
            StoredRecommendation(
              recommendation: _item,
              verdict: Sentiment.positive,
            ),
          ],
          proposal: StoredProposal(
            proposal: const Proposal(
              id: 9,
              summary: 'less jazz fusion',
              conversationId: 5,
            ),
            status: status,
          ),
        ),
      ],
    );

ProviderContainer _container(FakeApi api, {Duration? cardGap}) {
  final container = ProviderContainer(
    overrides: [
      apiProvider.overrideWithValue(api),
      // Opening a chat stops the preview: just_audio has no plugin under test.
      previewPlayerProvider.overrideWithValue(FakePlayer()),
      if (cardGap != null)
        chatProvider.overrideWith(() => ChatController(cardGap: cardGap)),
    ],
  );
  addTearDown(container.dispose);
  return container;
}

void main() {
  test('a second send while one is in flight is ignored', () async {
    final api = _api();
    final container = _container(api);
    final chat = container.read(chatProvider.notifier);

    final first = chat.send('one');
    final second = chat.send('two');
    await first;
    await second;

    expect(api.recommendCalls, ['one']);
  });

  test('the first send creates a conversation, the next reuses it', () async {
    final api = _api();
    final container = _container(api);
    final chat = container.read(chatProvider.notifier);

    await chat.send('one');
    await chat.send('two');

    expect(api.createCalls, 1);
    expect(api.lastConversationId, 7);
    expect(container.read(chatProvider).conversationId, 7);
  });

  test('opening a conversation replays its turns and its verdict', () async {
    final api = _api()..transcript = _storedTranscript('superseded');
    final container = _container(api);
    final chat = container.read(chatProvider.notifier);

    await chat.openConversation(5);

    final state = container.read(chatProvider);
    expect(state.conversationId, 5);
    expect(state.entries.map((entry) => entry.runtimeType), [
      UserMessage,
      AssistantMessage,
      RecommendationEntry,
      ProposalEntry,
    ]);
    expect(
      state.entries.whereType<ProposalEntry>().single.status,
      ProposalStatus.superseded,
    );
    expect(
      state.entries.whereType<RecommendationEntry>().single.verdict,
      Sentiment.positive,
    );
  });

  test('a transcript still in flight is dropped by a new chat', () async {
    final pending = Completer<ConversationTranscript>();
    final api = _api()..pendingTranscript = pending;
    final container = _container(api);
    final chat = container.read(chatProvider.notifier);

    final open = chat.openConversation(5);
    await pumpEventQueue();
    await chat.newConversation();
    pending.complete(_storedTranscript('accepted'));
    await open;

    final state = container.read(chatProvider);
    expect(state.entries, isEmpty);
    expect(state.conversationId, 7);
  });

  test(
    'a send blocked by a pending proposal opens the conversation holding it',
    () async {
      final api = _api()
        ..transcript = _storedTranscript('pending')
        ..recommendError = const ApiError(
          409,
          null,
          pendingProposal: Proposal(
            id: 9,
            summary: 'less jazz fusion',
            conversationId: 5,
          ),
        );
      final container = _container(api);
      final chat = container.read(chatProvider.notifier);

      await chat.send('more jazz fusion');

      final state = container.read(chatProvider);
      expect(state.conversationId, 5);
      expect(state.entries.whereType<ErrorEntry>(), isEmpty);
      expect(
        state.entries.whereType<ProposalEntry>().single.highlighted,
        isTrue,
      );
      expect(container.read(profileProvider).value?.pendingProposal?.id, 9);
    },
  );

  test(
    'a new chat with a pending proposal reopens its conversation instead',
    () async {
      final api = _api()..transcript = _storedTranscript('pending');
      final container = _container(api);
      final chat = container.read(chatProvider.notifier);
      await container.read(profileProvider.future);
      container.read(profileProvider.notifier).setPendingProposal(
        const Proposal(id: 9, summary: 'less jazz fusion', conversationId: 5),
      );

      await chat.newConversation();

      final state = container.read(chatProvider);
      expect(state.conversationId, 5);
      expect(state.entries.whereType<ProposalEntry>().single.highlighted, isTrue);
      expect(api.createCalls, 0);
    },
  );

  test('a proposal pending at startup opens its conversation', () async {
    final api = _api()
      ..transcript = _storedTranscript('pending')
      ..pendingProposal = const Proposal(
        id: 9,
        summary: 'less jazz fusion',
        conversationId: 5,
      );
    final container = _container(api);

    container.read(chatProvider);
    await pumpEventQueue();

    final state = container.read(chatProvider);
    expect(state.conversationId, 5);
    expect(state.entries.whereType<ProposalEntry>().single.highlighted, isTrue);
  });

  test(
    'a failed feedback call rolls back the verdict and keeps the preview playing',
    () async {
      final api = _api(
        reply: const ChatReply(items: [_item], summary: 'here', conversationId: 7),
      )..failFeedback = true;
      final container = _container(api, cardGap: Duration.zero);
      final chat = container.read(chatProvider.notifier);
      await chat.send('something');
      final card = container
          .read(chatProvider)
          .entries
          .whereType<RecommendationEntry>()
          .single;

      final verdict = chat.setVerdict(card, Sentiment.positive);
      // A preview started while the call is in flight must survive the rollback.
      await container
          .read(previewProvider.notifier)
          .toggle(card.id, _item.previewUrl!);
      await verdict;
      await pumpEventQueue();

      final after = container
          .read(chatProvider)
          .entries
          .whereType<RecommendationEntry>()
          .single;
      expect(after.verdict, isNull);
      expect(container.read(previewProvider).isPlaying(card.id), isTrue);
      expect(api.feedbackCalls, 1);
    },
  );

  test('tapping the same verdict twice is a no-op, not a clear', () async {
    final api = _api(
      reply: const ChatReply(items: [_item], summary: 'here', conversationId: 7),
    );
    final container = _container(api, cardGap: Duration.zero);
    final chat = container.read(chatProvider.notifier);
    await chat.send('something');
    final card = container
        .read(chatProvider)
        .entries
        .whereType<RecommendationEntry>()
        .single;

    await chat.setVerdict(card, Sentiment.positive);
    final liked = container
        .read(chatProvider)
        .entries
        .whereType<RecommendationEntry>()
        .single;
    await chat.setVerdict(liked, Sentiment.positive);

    expect(api.feedbackCalls, 1);
    expect(
      container
          .read(chatProvider)
          .entries
          .whereType<RecommendationEntry>()
          .single
          .verdict,
      Sentiment.positive,
    );
  });

  test(
    'newConversation and openConversation are no-ops while a send is in flight',
    () async {
      final pending = Completer<ChatReply>();
      final api = _api()..pendingRecommend = pending;
      final container = _container(api);
      final chat = container.read(chatProvider.notifier);

      final send = chat.send('one');
      await pumpEventQueue();
      await chat.newConversation();
      await chat.openConversation(5);

      expect(
        container.read(chatProvider).entries.whereType<UserMessage>(),
        isNotEmpty,
      );
      pending.complete(_reply);
      await send;

      expect(container.read(chatSendingProvider), isFalse);
      expect(api.recommendCalls, ['one']);
    },
  );

  test(
    'edited values reach confirm and mark the accepted entry edited',
    () async {
      final api = _api(
        reply: const ChatReply(
          items: [],
          summary: 'ok',
          conversationId: 7,
          proposal: Proposal(id: 1, summary: 'less jazz fusion'),
        ),
      );
      final container = _container(api);
      final chat = container.read(chatProvider.notifier);
      await chat.send('less jazz fusion');
      final entry = container
          .read(chatProvider)
          .entries
          .whereType<ProposalEntry>()
          .single;

      await chat.resolveProposal(
        entry,
        accept: true,
        edited: const EditedValues(genres: ['ambient']),
      );

      final result = container
          .read(chatProvider)
          .entries
          .whereType<ProposalEntry>()
          .single;
      expect(api.lastEdited?.toJson(), {
        'genres': ['ambient'],
      });
      expect(result.summary, 'less jazz fusion');
      expect(result.edited, isTrue);
      expect(result.status, ProposalStatus.accepted);
    },
  );

  test('a second confirm tap while one is in flight is ignored', () async {
    final pending = Completer<ConfirmResult>();
    final api = _api(
      reply: const ChatReply(
        items: [],
        summary: 'ok',
        conversationId: 7,
        proposal: Proposal(id: 1, summary: 'less jazz fusion'),
      ),
    )..pendingConfirm = pending;
    final container = _container(api);
    final chat = container.read(chatProvider.notifier);
    await chat.send('less jazz fusion');
    final entry = container
        .read(chatProvider)
        .entries
        .whereType<ProposalEntry>()
        .single;

    final first = chat.resolveProposal(entry, accept: true);
    await pumpEventQueue();
    final confirming = container
        .read(chatProvider)
        .entries
        .whereType<ProposalEntry>()
        .single;
    await chat.resolveProposal(confirming, accept: true);

    pending.complete(
      const ConfirmResult(accepted: true, rewrite: RewriteFields.none),
    );
    await first;

    expect(api.confirmCalls, 1);
  });

  test(
    'a failed confirm marks the proposal failed with an error, and accept again resends it',
    () async {
      final api = _api(
        reply: const ChatReply(
          items: [],
          summary: 'ok',
          conversationId: 7,
          proposal: Proposal(id: 1, summary: 'less jazz fusion'),
        ),
      )..confirmError = const ApiError(500, 'server hiccup');
      final container = _container(api);
      final chat = container.read(chatProvider.notifier);
      await chat.send('less jazz fusion');
      final entry = container
          .read(chatProvider)
          .entries
          .whereType<ProposalEntry>()
          .single;

      await chat.resolveProposal(entry, accept: true);
      final failed = container
          .read(chatProvider)
          .entries
          .whereType<ProposalEntry>()
          .single;
      expect(failed.status, ProposalStatus.failed);
      expect(failed.error, 'server hiccup');

      api.confirmError = null;
      await chat.resolveProposal(failed, accept: true);

      final resolved = container
          .read(chatProvider)
          .entries
          .whereType<ProposalEntry>()
          .single;
      expect(resolved.status, ProposalStatus.accepted);
      expect(resolved.error, isNull);
      expect(api.confirmCalls, 2);
    },
  );
}
