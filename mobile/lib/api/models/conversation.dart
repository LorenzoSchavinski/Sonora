import 'proposal.dart';
import 'recommendation.dart';
import 'utc_time.dart';

/// A conversation as the history list carries it.
class ConversationSummary {
  const ConversationSummary({
    required this.id,
    required this.title,
    required this.updatedAt,
  });

  factory ConversationSummary.fromJson(Map<String, dynamic> json) =>
      ConversationSummary(
        id: json['id'] as int,
        title: json['title'] as String?,
        updatedAt: parseUtc(json['updated_at'] as String),
      );

  final int id;

  /// Null until the backend titles the conversation from its first turn.
  final String? title;
  final DateTime updatedAt;
}

enum MessageRole { user, assistant }

/// A stored proposal: the reply's proposal plus the verdict it ended on.
class StoredProposal {
  const StoredProposal({required this.proposal, required this.status});

  factory StoredProposal.fromJson(Map<String, dynamic> json) => StoredProposal(
    proposal: Proposal.fromJson(json),
    status: json['status'] as String,
  );

  final Proposal proposal;

  /// The backend's status name, resolved to a status by the chat state.
  final String status;
}

/// A stored card: the recommendation plus the verdict left on it.
class StoredRecommendation {
  const StoredRecommendation({required this.recommendation, this.verdict});

  factory StoredRecommendation.fromJson(Map<String, dynamic> json) {
    final verdict = json['verdict'];
    return StoredRecommendation(
      recommendation: Recommendation.fromJson(json),
      verdict: verdict is String ? Sentiment.values.byName(verdict) : null,
    );
  }

  final Recommendation recommendation;

  /// Null while the user never voted on the card.
  final Sentiment? verdict;
}

/// One stored turn; an assistant turn also carries its cards and proposal.
class ConversationMessage {
  const ConversationMessage({
    required this.id,
    required this.role,
    required this.content,
    required this.createdAt,
    this.recommendations = const [],
    this.proposal,
  });

  factory ConversationMessage.fromJson(Map<String, dynamic> json) {
    final proposal = json['proposal'];
    return ConversationMessage(
      id: json['id'] as int,
      role: MessageRole.values.byName(json['role'] as String),
      content: json['content'] as String,
      createdAt: parseUtc(json['created_at'] as String),
      recommendations: [
        for (final item
            in json['recommendations'] as List<dynamic>? ?? const [])
          StoredRecommendation.fromJson(item as Map<String, dynamic>),
      ],
      proposal: proposal is Map<String, dynamic>
          ? StoredProposal.fromJson(proposal)
          : null,
    );
  }

  final int id;
  final MessageRole role;
  final String content;
  final DateTime createdAt;
  final List<StoredRecommendation> recommendations;
  final StoredProposal? proposal;
}

class ConversationTranscript {
  const ConversationTranscript({required this.id, required this.messages});

  factory ConversationTranscript.fromJson(Map<String, dynamic> json) =>
      ConversationTranscript(
        id: json['id'] as int,
        messages: [
          for (final message in json['messages'] as List<dynamic>? ?? const [])
            ConversationMessage.fromJson(message as Map<String, dynamic>),
        ],
      );

  final int id;
  final List<ConversationMessage> messages;
}
