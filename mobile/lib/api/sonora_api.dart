import 'models/auth_user.dart';
import 'models/chat_reply.dart';
import 'models/conversation.dart';
import 'models/generation_job.dart';
import 'models/library.dart';
import 'models/profile.dart';
import 'models/proposal.dart';
import 'models/recommendation.dart';
import 'models/rewrite.dart';
import 'models/turn_stage.dart';

class EditResult {
  const EditResult({required this.profile, required this.rewrite});

  final Profile profile;
  final RewriteFields rewrite;
}

/// What `/me` answers: the profile, plus a proposal still awaiting a verdict.
class MeResult {
  const MeResult({this.profile, this.pendingProposal});

  /// Null when this session has no profile yet.
  final Profile? profile;
  final Proposal? pendingProposal;
}

abstract class SonoraApi {
  /// Registers then signs in, so the token is stored before it returns.
  Future<AuthUser> register(String email, String password);

  Future<AuthUser> login(String email, String password);

  Future<void> logout();

  Future<AuthUser> authMe();

  Future<MeResult> me();

  /// Queues profile generation and answers the job id to poll.
  Future<String> startGeneration(
    GenerationSource source,
    String value, {
    String? language,
  });

  Future<GenerationJob> getJob(String jobId);

  /// An omitted taste list stays as it is, an empty one clears it;
  /// [expectedVersion] is required whenever a list is sent.
  Future<EditResult> editProfile({
    String? displayText,
    String? preferredCatalog,
    String? language,
    List<String>? genres,
    List<String>? instruments,
    List<String>? artistsCore,
    List<String>? avoid,
    int? expectedVersion,
  });

  Future<ConfirmResult> confirm(
    int id, {
    required bool accept,
    EditedValues? edited,
  });

  Future<RewriteFields> feedback({
    required int conversationId,
    required String source,
    required String sourceId,
    required Sentiment sentiment,
  });

  /// Sets the verdict on one stored row, as the library names it.
  Future<VerdictResult> recommendationFeedback(
    int recommendationId,
    Sentiment sentiment,
  );

  /// Newest first; [cursor] is the previous page's `nextCursor`.
  Future<LibraryPage> listLibrary({
    required LibraryFilter filter,
    String query = '',
    int? cursor,
  });

  /// Reuses the newest empty conversation, so two calls without a turn in
  /// between answer with the same one.
  Future<ConversationSummary> createConversation();

  /// Newest first.
  Future<List<ConversationSummary>> listConversations();

  Future<ConversationTranscript> getConversation(int id);

  Future<ChatReply> recommend(String message, int conversationId, {int? limit});

  /// Null when no turn is running in the chat, or it has not reached a public step.
  Future<TurnStage?> turnProgress(int conversationId);
}
