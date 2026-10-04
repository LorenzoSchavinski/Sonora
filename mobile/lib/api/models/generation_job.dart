import 'profile.dart';

/// Which generate route a job was started from.
enum GenerationSource { description, playlist }

enum GenerationStatus { queued, running, succeeded, failed, interrupted }

enum GenerationStage { fetching, enriching, writing, saving }

/// A generation that ended without a profile; [code] picks the localized text
/// and [message] is the server's fallback, both absent when interrupted.
class GenerationFailure implements Exception {
  const GenerationFailure({this.code, this.message});

  final String? code;
  final String? message;

  @override
  String toString() => message ?? 'generation interrupted';
}

/// The backend's "text"/"playlist" wire values for [GenerationSource].
GenerationSource _sourceOf(String value) => switch (value) {
  'text' => GenerationSource.description,
  'playlist' => GenerationSource.playlist,
  _ => throw FormatException('unknown generation source: $value'),
};

/// One poll of a profile generation job.
class GenerationJob {
  const GenerationJob({
    required this.status,
    required this.source,
    this.stage,
    this.done = 0,
    this.total,
    this.profile,
    this.error,
  });

  factory GenerationJob.fromJson(Map<String, dynamic> json) {
    final stage = json['stage'];
    final profile = json['profile'];
    final error = json['error'];
    return GenerationJob(
      status: GenerationStatus.values.byName(json['status'] as String),
      source: _sourceOf(json['source'] as String),
      stage: stage is String ? GenerationStage.values.byName(stage) : null,
      done: json['done'] as int? ?? 0,
      total: json['total'] as int?,
      profile: profile is Map<String, dynamic>
          ? Profile.fromJson(profile)
          : null,
      error: error is Map<String, dynamic>
          ? GenerationFailure(
              code: error['code'] as String?,
              message: error['message'] as String?,
            )
          : null,
    );
  }

  final GenerationStatus status;
  final GenerationSource source;

  /// Null while the job is still queued.
  final GenerationStage? stage;
  final int done;

  /// Null on the stages that cannot count their work.
  final int? total;

  /// Carried only by a succeeded job.
  final Profile? profile;
  final GenerationFailure? error;
}
