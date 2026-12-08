import 'proposal.dart';
import 'recommendation.dart';
import 'rewrite.dart';

class ChatReply {
  const ChatReply({
    required this.items,
    required this.summary,
    required this.conversationId,
    this.messageId,
    this.proposal,
    this.rewrite = RewriteFields.none,
  });

  factory ChatReply.fromJson(Map<String, dynamic> json) {
    final proposal = json['proposal'];
    return ChatReply(
      items: [
        for (final item in json['items'] as List<dynamic>? ?? const [])
          Recommendation.fromJson(item as Map<String, dynamic>),
      ],
      summary: json['summary'] as String? ?? '',
      conversationId: json['conversation_id'] as int,
      messageId: json['message_id'] as int?,
      proposal: proposal is Map<String, dynamic>
          ? Proposal.fromJson(proposal)
          : null,
      rewrite: RewriteFields.fromJson(json),
    );
  }

  final List<Recommendation> items;
  final String summary;

  /// The conversation this turn was stored in.
  final int conversationId;

  /// The stored assistant message; null when the turn was not persisted.
  final int? messageId;
  final Proposal? proposal;
  final RewriteFields rewrite;
}
