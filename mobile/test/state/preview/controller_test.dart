import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:just_audio/just_audio.dart';
import 'package:sonora/api/models/chat_reply.dart';
import 'package:sonora/api/models/recommendation.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/chat_controller.dart';
import 'package:sonora/state/chat_entry.dart';
import 'package:sonora/state/preview/controller.dart';
import 'package:sonora/state/preview/player.dart';

import '../../support/fake_api.dart';
import '../../support/fake_player.dart';

const _first = Recommendation(
  id: 'x1',
  title: 'song',
  artist: 'artist',
  source: 'spotify',
  reason: 'reason',
  previewUrl: 'https://example.invalid/one.mp3',
);

const _second = Recommendation(
  id: 'x2',
  title: 'other song',
  artist: 'artist',
  source: 'spotify',
  reason: 'reason',
  previewUrl: 'https://example.invalid/two.mp3',
);

/// A container holding a transcript of [items], ready to toggle previews on.
Future<(ProviderContainer, FakePlayer, List<RecommendationEntry>)> _transcript(
  List<Recommendation> items,
) async {
  final player = FakePlayer();
  final container = ProviderContainer(
    overrides: [
      apiProvider.overrideWithValue(
        FakeApi(
          reply: ChatReply(
            items: items,
            summary: 'here',
            conversationId: 1,
          ),
        ),
      ),
      previewPlayerProvider.overrideWithValue(player),
      chatProvider.overrideWith(() => ChatController(cardGap: Duration.zero)),
    ],
  );
  addTearDown(container.dispose);
  await container.read(chatProvider.notifier).send('something');
  return (container, player, _cards(container));
}

List<RecommendationEntry> _cards(ProviderContainer container) => container
    .read(chatProvider)
    .entries
    .whereType<RecommendationEntry>()
    .toList();

void main() {
  test('a newer tap on another card supersedes the one in flight', () async {
    final (container, player, cards) = await _transcript([_first, _second]);
    final preview = container.read(previewProvider.notifier);
    final loading = Completer<void>();
    player.pendingSetUrl = loading;

    final first = preview.toggle(cards[0].id, _first.previewUrl!);
    await pumpEventQueue();
    final second = preview.toggle(cards[1].id, _second.previewUrl!);
    await pumpEventQueue();
    loading.complete();
    await first;
    await second;

    expect(player.playCalls, 1);
    expect(container.read(previewProvider).currentEntryId, cards[1].id);
    expect(container.read(previewProvider).loading, isFalse);
    expect(container.read(previewProvider).isPlaying(cards[0].id), isFalse);
  });

  test('a tap on the paused entry resumes instead of reloading', () async {
    final (container, player, cards) = await _transcript([_first]);
    final preview = container.read(previewProvider.notifier);

    await preview.toggle(cards[0].id, _first.previewUrl!);
    await preview.toggle(cards[0].id, _first.previewUrl!);
    await preview.toggle(cards[0].id, _first.previewUrl!);

    expect(player.setUrlCalls, [_first.previewUrl]);
    expect(player.pauseCalls, 1);
    expect(player.playCalls, 2);
  });

  test('a completed clip clears the card and drops the source', () async {
    final (container, player, cards) = await _transcript([_first]);
    final preview = container.read(previewProvider.notifier);
    await preview.toggle(cards[0].id, _first.previewUrl!);
    await pumpEventQueue();
    expect(container.read(previewProvider).isPlaying(cards[0].id), isTrue);

    player.emit(playing: true, processing: ProcessingState.completed);
    await pumpEventQueue();

    expect(container.read(previewProvider).isPlaying(cards[0].id), isFalse);
    expect(container.read(previewProvider).currentEntryId, isNull);
  });
}
