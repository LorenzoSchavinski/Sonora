import 'dart:async';

import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/models/auth_user.dart';
import 'package:sonora/api/models/chat_reply.dart';
import 'package:sonora/api/models/conversation.dart';
import 'package:sonora/api/models/generation_job.dart';
import 'package:sonora/api/models/library.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/models/proposal.dart';
import 'package:sonora/api/models/recommendation.dart';
import 'package:sonora/api/models/rewrite.dart';
import 'package:sonora/api/models/turn_stage.dart';
import 'package:sonora/api/sonora_api.dart';

/// A seeded profile, shared by tests that need one already on the api.
const sampleProfile = Profile(
  displayText:
      'Core identity: indie, soul and alternative with textured, hand-made production.\n'
      'Anchor artists: Bon Iver, Little Simz, Radiohead.',
  tasteFeatures: TasteFeatures(
    genres: [
      'indie',
      'alternative',
      'soul',
      'experimental hip hop',
      'jazz fusion',
      'electronic',
    ],
    instruments: ['guitar', 'piano', 'synths', 'expressive vocals'],
    artistsCore: ['bon iver', 'little simz', 'radiohead'],
    avoid: ['overly polished production'],
  ),
  version: 1,
  preferredCatalog: 'spotify',
);

/// The genre/instrument vocabulary a taste-list edit is checked against.
const _vocab = {
  'indie',
  'alternative',
  'soul',
  'experimental hip hop',
  'jazz fusion',
  'jazz',
  'electronic',
  'ambient',
  'guitar',
  'piano',
  'synths',
  'expressive vocals',
  'drums',
  'strings',
};

/// Hands back canned answers with no Future.delayed anywhere, so tests driving
/// the fake clock get no stray timers.
class FakeApi implements SonoraApi {
  FakeApi({
    this.reply = const ChatReply(items: [], summary: 'ok', conversationId: 1),
  });

  final ChatReply reply;

  Profile? profile;

  /// What [listConversations] answers with.
  List<ConversationSummary> conversations = const [];

  /// The id [createConversation] hands back.
  int createConversationId = 1;
  int createCalls = 0;

  /// What [getConversation] answers with.
  ConversationTranscript transcript = const ConversationTranscript(
    id: 1,
    messages: [],
  );
  Completer<ConversationTranscript>? pendingTranscript;

  /// What [startGeneration] hands back.
  String jobId = 'job-1';

  /// Answered in order by [getJob]; the last one repeats.
  List<GenerationJob> jobPolls = const [];

  /// Thrown instead of the matching [jobPolls] entry when non-null.
  List<Object?> jobErrors = const [];

  /// Per-job answers for [getJob], checked before [jobPolls].
  Map<String, List<GenerationJob>> jobPollsById = const {};
  String? lastJobId;
  int getJobCalls = 0;
  final Map<String, int> _getJobCallsById = {};

  /// Thrown by the next edit instead of answering it.
  ApiError? editError;
  Completer<EditResult>? pendingEdit;
  bool failMeOnce = false;
  Completer<MeResult>? pendingMe;

  /// What [me] reports as still unresolved.
  Proposal? pendingProposal;

  /// What [authMe], [login] and [register] answer with.
  AuthUser? user;

  /// Thrown by [authMe] instead of answering it.
  Object? authError;
  int loginCalls = 0;
  int logoutCalls = 0;

  /// Thrown by [confirm] instead of answering it.
  ApiError? confirmError;
  Completer<ConfirmResult>? pendingConfirm;
  int confirmCalls = 0;

  /// The edits the last [confirm] carried.
  EditedValues? lastEdited;

  /// Thrown by [recommend] instead of answering it.
  ApiError? recommendError;
  Completer<ChatReply>? pendingRecommend;
  final List<String> recommendCalls = [];
  int? lastConversationId;

  /// Thrown by [feedback] instead of answering it.
  bool failFeedback = false;
  Completer<RewriteFields>? pendingFeedback;
  int feedbackCalls = 0;

  /// What [turnProgress] answers with.
  TurnStage? turnStage;

  /// What [listLibrary] answers with.
  LibraryPage libraryPage = const LibraryPage(items: []);
  Completer<LibraryPage>? pendingLibrary;

  /// Thrown by [listLibrary] instead of answering it.
  ApiError? libraryError;

  /// What [recommendationFeedback] answers with.
  VerdictResult verdictResult = const VerdictResult();
  Completer<VerdictResult>? pendingVerdict;

  @override
  Future<AuthUser> register(String email, String password) async {
    final error = authError;
    if (error != null) throw error;
    return user!;
  }

  @override
  Future<AuthUser> login(String email, String password) async {
    loginCalls++;
    final error = authError;
    if (error != null) throw error;
    return user!;
  }

  @override
  Future<void> logout() async {
    logoutCalls++;
  }

  @override
  Future<AuthUser> authMe() async {
    final error = authError;
    if (error != null) throw error;
    return user!;
  }

  @override
  Future<ChatReply> recommend(
    String message,
    int conversationId, {
    int? limit,
  }) async {
    recommendCalls.add(message);
    lastConversationId = conversationId;
    final error = recommendError;
    if (error != null) throw error;
    final pending = pendingRecommend;
    if (pending != null) return pending.future;
    return reply;
  }

  @override
  Future<TurnStage?> turnProgress(int conversationId) async => turnStage;

  @override
  Future<ConversationSummary> createConversation() async {
    createCalls++;
    return ConversationSummary(
      id: createConversationId,
      title: null,
      updatedAt: DateTime.utc(2026, 1, 1),
    );
  }

  @override
  Future<List<ConversationSummary>> listConversations() async => conversations;

  @override
  Future<ConversationTranscript> getConversation(int id) async {
    final pending = pendingTranscript;
    if (pending != null) return pending.future;
    return transcript;
  }

  @override
  Future<MeResult> me() async {
    if (failMeOnce) {
      failMeOnce = false;
      throw const ApiError(0, null, kind: ApiErrorKind.offline);
    }
    final pending = pendingMe;
    if (pending != null) return pending.future;
    return MeResult(profile: profile, pendingProposal: pendingProposal);
  }

  @override
  Future<String> startGeneration(
    GenerationSource source,
    String value, {
    String? language,
  }) async => jobId;

  @override
  Future<GenerationJob> getJob(String id) async {
    lastJobId = id;
    final polls = jobPollsById[id];
    if (polls != null) {
      final index = _getJobCallsById[id] ?? 0;
      _getJobCallsById[id] = index + 1;
      return polls[index < polls.length ? index : polls.length - 1];
    }
    final index = getJobCalls++;
    if (index < jobErrors.length && jobErrors[index] != null) {
      throw jobErrors[index]!;
    }
    return jobPolls[index < jobPolls.length ? index : jobPolls.length - 1];
  }

  /// Validates and applies a taste-list edit the same way the backend does,
  /// so tests can exercise the real unknown-terms/version-conflict paths.
  @override
  Future<EditResult> editProfile({
    String? displayText,
    String? preferredCatalog,
    String? language,
    List<String>? genres,
    List<String>? instruments,
    List<String>? artistsCore,
    List<String>? avoid,
    int? expectedVersion,
  }) async {
    final error = editError;
    if (error != null) throw error;
    final pending = pendingEdit;
    if (pending != null) return pending.future;
    final current = profile!;
    final edited =
        genres != null ||
        instruments != null ||
        artistsCore != null ||
        avoid != null;
    if (edited) {
      if (expectedVersion == null) {
        throw const ApiError(
          422,
          'the profile version is required to change the taste lists.',
          code: 'expected_version_required',
        );
      }
      final unknown = [
        for (final term in [...?genres, ...?instruments])
          if (!_vocab.contains(term.toLowerCase())) term,
      ];
      if (unknown.isNotEmpty) {
        throw ApiError(
          422,
          'some of those terms are not in the vocabulary.',
          code: 'unknown_terms',
          terms: unknown,
        );
      }
      if (expectedVersion != current.version) {
        throw const ApiError(
          409,
          'this profile changed somewhere else.',
          code: 'version_conflict',
        );
      }
    }
    profile = current.copyWith(
      displayText: displayText,
      tasteFeatures: edited
          ? current.tasteFeatures.copyWith(
              genres: genres,
              instruments: instruments,
              artistsCore: artistsCore,
              avoid: avoid,
            )
          : null,
      preferredCatalog: preferredCatalog,
      version: current.version + 1,
    );
    return EditResult(profile: profile!, rewrite: RewriteFields.none);
  }

  @override
  Future<ConfirmResult> confirm(
    int id, {
    required bool accept,
    EditedValues? edited,
  }) async {
    confirmCalls++;
    lastEdited = edited;
    final error = confirmError;
    if (error != null) throw error;
    final pending = pendingConfirm;
    if (pending != null) return pending.future;
    return ConfirmResult(accepted: accept, rewrite: RewriteFields.none);
  }

  @override
  Future<RewriteFields> feedback({
    required int conversationId,
    required String source,
    required String sourceId,
    required Sentiment sentiment,
  }) async {
    feedbackCalls++;
    if (failFeedback) throw const ApiError(500, 'feedback failed');
    final pending = pendingFeedback;
    if (pending != null) return pending.future;
    return RewriteFields.none;
  }

  @override
  Future<VerdictResult> recommendationFeedback(
    int recommendationId,
    Sentiment sentiment,
  ) async {
    final pending = pendingVerdict;
    if (pending != null) return pending.future;
    return verdictResult;
  }

  @override
  Future<LibraryPage> listLibrary({
    required LibraryFilter filter,
    String query = '',
    int? cursor,
  }) async {
    final error = libraryError;
    if (error != null) throw error;
    final pending = pendingLibrary;
    if (pending != null) return pending.future;
    return libraryPage;
  }
}
