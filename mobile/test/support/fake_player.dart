import 'dart:async';

import 'package:just_audio/just_audio.dart';

/// Stands in for the preview player: just_audio has no plugin under flutter test.
class FakePlayer extends AudioPlayer {
  FakePlayer()
    : super(handleInterruptions: false, androidApplyAudioAttributes: false);

  final _states = StreamController<PlayerState>.broadcast();
  final List<String> setUrlCalls = [];
  int playCalls = 0;
  int pauseCalls = 0;

  /// Holds every [setUrl] open until completed, so a test can order two taps.
  Completer<void>? pendingSetUrl;
  bool failSetUrl = false;
  bool _playing = false;

  @override
  bool get playing => _playing;

  @override
  Stream<PlayerState> get playerStateStream => _states.stream;

  @override
  Stream<Duration> get positionStream => const Stream.empty();

  @override
  Duration? get duration => const Duration(seconds: 30);

  @override
  Future<Duration?> setUrl(
    String url, {
    Map<String, String>? headers,
    Duration? initialPosition,
    bool preload = true,
    dynamic tag,
  }) async {
    setUrlCalls.add(url);
    await pendingSetUrl?.future;
    if (failSetUrl) throw Exception('no source');
    return duration;
  }

  @override
  Future<void> play() async {
    playCalls++;
    emit(playing: true);
  }

  @override
  Future<void> pause() async {
    pauseCalls++;
    emit();
  }

  @override
  Future<void> stop() async => emit();

  /// Pushes a player state onto the stream the preview controller listens to.
  void emit({
    bool playing = false,
    ProcessingState processing = ProcessingState.ready,
  }) {
    _playing = playing;
    _states.add(PlayerState(playing, processing));
  }

  @override
  Future<void> dispose() => _states.close();
}
