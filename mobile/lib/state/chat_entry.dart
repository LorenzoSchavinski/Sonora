import '../api/api_error.dart';
import '../api/models/proposal.dart';
import '../api/models/recommendation.dart';

/// Every backend status is spelled exactly like its name here; [confirming] and
/// [failed] are local to a card being resolved.
enum ProposalStatus {
  pending,
  confirming,
  accepted,
  rejected,
  superseded,
  applied,
  failed;

  /// Whether the card still waits on the user.
  bool get open => this == pending || this == confirming || this == failed;
}

int _nextEntryId = 0;

/// One row of the transcript, keyed by [id] so a tile tracks its own entry across rebuilds.
sealed class ChatEntry {
  ChatEntry({int? id}) : id = id ?? _nextEntryId++;

  final int id;
}

final class UserMessage extends ChatEntry {
  UserMessage(this.text, this.sentAt);

  final String text;

  /// Local time; the tile formats it for the current locale.
  final DateTime sentAt;
}

final class AssistantMessage extends ChatEntry {
  AssistantMessage(this.text);

  final String text;
}

final class TypingIndicator extends ChatEntry {}

final class RecommendationEntry extends ChatEntry {
  RecommendationEntry({
    required this.item,
    this.verdict,
    this.messageId,
    super.id,
  });

  final Recommendation item;
  final Sentiment? verdict;

  /// The stored assistant message the card belongs to; null when the turn was not persisted.
  final int? messageId;

  RecommendationEntry copyWith({Sentiment? verdict}) => RecommendationEntry(
    item: item,
    verdict: verdict ?? this.verdict,
    messageId: messageId,
    id: id,
  );
}

final class ProposalEntry extends ChatEntry {
  ProposalEntry({
    required this.proposal,
    required this.summary,
    this.status = ProposalStatus.pending,
    this.edited = false,
    this.highlighted = false,
    this.error,
    this.errorKind = ApiErrorKind.server,
    super.id,
  });

  final Proposal proposal;

  /// The backend's rendering of the change.
  final String summary;
  final ProposalStatus status;

  /// Whether the user accepted with edits.
  final bool edited;

  /// Set on the card a blocked send sent the user back to; the next status
  /// change clears it.
  final bool highlighted;

  /// A failed confirm's server detail; null when it carried none.
  final String? error;

  /// Which copy the card shows when [error] is null.
  final ApiErrorKind errorKind;

  ProposalEntry copyWith({
    ProposalStatus? status,
    bool? edited,
    String? error,
    ApiErrorKind errorKind = ApiErrorKind.server,
  }) => ProposalEntry(
    proposal: proposal,
    summary: summary,
    status: status ?? this.status,
    edited: edited ?? this.edited,
    error: error,
    errorKind: errorKind,
    id: id,
  );
}

final class RewriteEntry extends ChatEntry {}

/// The profile changes a transcript note reports.
enum ProfileChange { updated, rewritten }

final class EventLine extends ChatEntry {
  EventLine(this.change, this.version);

  final ProfileChange change;

  /// The profile version the change landed as.
  final int version;
}

/// A transcript that failed to load; nothing to resend, so the tile owns its copy.
final class TranscriptErrorEntry extends ChatEntry {}

final class ErrorEntry extends ChatEntry {
  ErrorEntry(this.text, this.kind, this.retryMessage);

  /// Null when the failure carried no server detail; the tile localizes one.
  final String? text;

  /// Which copy the tile localizes when [text] is null.
  final ApiErrorKind kind;

  /// The turn to resend from the try again link.
  final String retryMessage;
}
