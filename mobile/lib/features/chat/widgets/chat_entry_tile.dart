import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:intl/intl.dart';

import '../../../l10n/error_text.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../state/chat_controller.dart';
import '../../../state/chat_entry.dart';
import '../../../widgets/motion/rise_in.dart';
import '../../../widgets/progress/rewrite_card.dart';
import 'event_note.dart';
import 'message_bubble.dart';
import 'proposal_card.dart';
import 'recommendation_card.dart';
import 'time_stamp.dart';
import 'turn_progress.dart';

/// One transcript slot; entries are immutable value objects, so an untouched
/// tile rebuilds cheaply when the list around it changes.
class ChatEntryTile extends ConsumerWidget {
  const ChatEntryTile({required this.entry, super.key});

  final ChatEntry entry;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return RiseIn(index: 0, child: _view(context, ref, entry));
  }

  Widget _view(BuildContext context, WidgetRef ref, ChatEntry entry) =>
      switch (entry) {
        UserMessage(:final text, :final sentAt) => Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            MessageBubble(text: text, fromUser: true),
            TimeStamp(
              text: DateFormat.jm(
                Localizations.localeOf(context).toLanguageTag(),
              ).format(sentAt),
            ),
          ],
        ),
        AssistantMessage(:final text) => MessageBubble(
          text: text,
          fromUser: false,
        ),
        TypingIndicator() => const TurnProgress(),
        final RecommendationEntry card => RecommendationCard(entry: card),
        final ProposalEntry proposal => ProposalCard(entry: proposal),
        RewriteEntry() => const RewriteCard(),
        final EventLine line => EventNote(
          text: _eventText(AppText.of(context), line),
        ),
        TranscriptErrorEntry() => MessageBubble(
          text: AppText.of(context).transcriptLoadError,
          fromUser: false,
        ),
        final ErrorEntry error => _errorBubble(context, ref, error),
      };

  String _eventText(AppText text, EventLine line) => switch (line.change) {
    ProfileChange.updated => text.profileUpdatedEvent(line.version),
    ProfileChange.rewritten => text.profileRewrittenEvent(line.version),
  };

  Widget _errorBubble(BuildContext context, WidgetRef ref, ErrorEntry error) {
    final text = AppText.of(context);
    return MessageBubble(
      text:
          error.text ??
          clientErrorText(text, error.kind) ??
          text.genericErrorMessage,
      fromUser: false,
      onRetry: () => ref.read(chatProvider.notifier).retry(error),
    );
  }
}
