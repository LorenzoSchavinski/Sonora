import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:just_audio/just_audio.dart';

import 'player.dart';

final previewProvider = NotifierProvider<PreviewController, PreviewState>(
  PreviewController.new,
);

class PreviewState {
  const PreviewState({
    this.currentEntryId,
    this.loading = false,
    this.playing = false,
    this.unavailable = const {},
  });

  /// The entry the player's source belongs to, still being fetched while [loading].
  final int? currentEntryId;
  final bool loading;
  final bool playing;

  /// Entries whose preview url failed to load.
  final Set<int> unavailable;

  bool isPlaying(int entryId) => playing && entryId == currentEntryId;
}

/// Owns preview playback for the whole transcript: cards only tap and read.
class PreviewController extends Notifier<PreviewState> {
  /// The newest tap wins, so a late [AudioPlayer.setUrl] cannot touch state.
  int _tap = 0;

  @override
  PreviewState build() {
    final subscription = ref
        .read(previewPlayerProvider)
        .playerStateStream
        .listen(_mirror);
    ref.onDispose(subscription.cancel);
    return const PreviewState();
  }

  Future<void> toggle(int entryId, String url) async {
    final player = ref.read(previewPlayerProvider);
    final token = ++_tap;
    if (entryId == state.currentEntryId && !state.loading) {
      if (player.playing) return player.pause();
      unawaited(player.play());
      return;
    }
    state = PreviewState(
      currentEntryId: entryId,
      loading: true,
      unavailable: state.unavailable,
    );
    try {
      await player.setUrl(url);
    } catch (_) {
      if (token != _tap) return;
      state = PreviewState(unavailable: {...state.unavailable, entryId});
      return;
    }
    if (token != _tap) return;
    state = PreviewState(
      currentEntryId: entryId,
      unavailable: state.unavailable,
    );
    unawaited(player.play());
  }

  /// Follows the player whatever moved it: tap, call, unplug or end of clip.
  void _mirror(PlayerState playerState) {
    final current = state.currentEntryId;
    if (current == null || state.loading) return;
    if (playerState.processingState == ProcessingState.completed) {
      // Spent source: the next tap reloads instead of resuming at the end.
      state = PreviewState(unavailable: state.unavailable);
    } else {
      state = PreviewState(
        currentEntryId: current,
        playing: playerState.playing,
        unavailable: state.unavailable,
      );
    }
  }
}
