import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../api/api_error.dart';
import '../api/models/generation_job.dart';
import '../api/sonora_api.dart';
import 'api_provider.dart';
import 'generation_job_store.dart';
import 'login_generation_provider.dart';
import 'profile_controller.dart';
import 'settings_controller.dart';
import 'shared_preferences_provider.dart';

/// Where a polled generation job currently is.
class GenerationProgress {
  const GenerationProgress({this.source, this.stage, this.done = 0, this.total});

  /// Null until the first poll answers, e.g. right after a resume.
  final GenerationSource? source;
  final GenerationStage? stage;
  final int done;

  /// Null on the stages that cannot count their work.
  final int? total;
}

/// Null while no job is polled; an error once a job ends without a profile.
final generationProvider =
    NotifierProvider<GenerationController, AsyncValue<GenerationProgress>?>(
      GenerationController.new,
    );

/// Runs a profile generation job and hands its profile to [profileProvider].
class GenerationController extends Notifier<AsyncValue<GenerationProgress>?> {
  static const _pollFast = Duration(milliseconds: 1500);
  static const _pollSlow = Duration(seconds: 4);

  /// How long the fast poll runs before it backs off.
  static const _backOffAfter = Duration(seconds: 20);

  /// Bumped on every generation start so a superseded poll can't touch state.
  int _pollGeneration = 0;

  late bool _disposed;

  SonoraApi get _api => ref.read(apiProvider);

  /// Read lazily: the override only has to exist once a generation runs.
  SharedPreferences get _prefs => ref.read(sharedPreferencesProvider);

  /// Captured before an api call: a sign in or out lands a new one, and the
  /// answer to the old session is then dropped.
  int get _session => ref.read(loginGenerationProvider);

  String get _language => ref.read(settingsProvider).language.wireCode;

  @override
  AsyncValue<GenerationProgress>? build() {
    // Each sign in and out rebuilds on this same instance: the bump strands the
    // prior build's poll loop.
    ref.watch(loginGenerationProvider);
    _disposed = false;
    _pollGeneration++;
    ref.onDispose(() => _disposed = true);
    return null;
  }

  Future<void> generateFromText(String description) =>
      _generate(GenerationSource.description, description);

  Future<void> generateFromPlaylist(String url) =>
      _generate(GenerationSource.playlist, url);

  Future<void> _generate(GenerationSource source, String value) async {
    final session = _session;
    final generation = ++_pollGeneration;
    state = AsyncValue.data(GenerationProgress(source: source));
    final String jobId;
    try {
      jobId = await _api.startGeneration(source, value, language: _language);
    } catch (error, stack) {
      if (_stale(generation) || session != _session) return;
      state = AsyncValue.error(error, stack);
      return;
    }
    if (_stale(generation) || session != _session) return;
    await _prefs.setString(generationJobKey, jobId);
    await _poll(jobId, session, generation);
  }

  /// Picks up a job an earlier run left behind; false when none is stored.
  Future<bool> resume() async {
    final jobId = _prefs.getString(generationJobKey);
    if (jobId == null) return false;
    final generation = ++_pollGeneration;
    state = const AsyncValue.data(GenerationProgress());
    unawaited(_poll(jobId, _session, generation));
    return true;
  }

  /// True once a dispose or a newer generation has taken this loop's place.
  bool _stale(int generation) => _disposed || generation != _pollGeneration;

  /// Polls until the job ends, backing off once it drags on; a 404 fails and
  /// drops the stored id at once, other errors fail after 3 misses and keep it.
  Future<void> _poll(String jobId, int session, int generation) async {
    var elapsed = Duration.zero;
    var failures = 0;
    while (true) {
      final delay = elapsed < _backOffAfter ? _pollFast : _pollSlow;
      await Future<void>.delayed(delay);
      elapsed += delay;
      if (_stale(generation)) return;
      final GenerationJob job;
      try {
        job = await _api.getJob(jobId);
      } catch (error, stack) {
        final gone = error is ApiError && error.status == 404;
        failures++;
        if (!gone && failures < 3) continue;
        if (!_stale(generation) && session == _session) {
          state = AsyncValue.error(error, stack);
          if (gone) await _clearStoredJob(generation);
        }
        return;
      }
      failures = 0;
      if (_stale(generation) || session != _session) return;
      switch (job.status) {
        case GenerationStatus.queued:
        case GenerationStatus.running:
          state = AsyncValue.data(
            GenerationProgress(
              source: job.source,
              stage: job.stage,
              done: job.done,
              total: job.total,
            ),
          );
        case GenerationStatus.succeeded:
          ref.read(profileProvider.notifier).setGenerated(job.profile);
          state = null;
          await _clearStoredJob(generation);
          return;
        case GenerationStatus.failed:
        case GenerationStatus.interrupted:
          state = AsyncValue.error(
            job.error ?? const GenerationFailure(),
            StackTrace.current,
          );
          await _clearStoredJob(generation);
          return;
      }
    }
  }

  /// Drops the stored job id once a poll reaches a terminal outcome.
  Future<void> _clearStoredJob(int generation) async {
    if (!_stale(generation)) await _prefs.remove(generationJobKey);
  }
}
