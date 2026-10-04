import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../api/models/conversation.dart';
import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../l10n/relative_time.dart';
import '../../../state/clock_provider.dart';
import '../../../state/conversations_provider.dart';

/// Popup under the header listing past conversations.
class HistoryMenu extends ConsumerWidget {
  const HistoryMenu({required this.onSelected, super.key});

  /// Carries the picked conversation's id.
  final ValueChanged<int> onSelected;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.colors;
    return TweenAnimationBuilder<double>(
      tween: Tween<double>(begin: 0, end: 1),
      duration: const Duration(milliseconds: 220),
      curve: SonoraCurves.easeOut,
      builder: (context, t, child) => Opacity(
        opacity: t,
        child: Transform.scale(
          scale: 0.94 + 0.06 * t,
          alignment: Alignment.topLeft,
          child: child,
        ),
      ),
      child: Container(
        width: 250,
        padding: const EdgeInsets.all(8),
        decoration: BoxDecoration(
          color: colors.surfaceInput,
          border: Border.all(color: colors.divider),
          borderRadius: BorderRadius.circular(16),
          boxShadow: const [
            BoxShadow(
              color: Color.fromRGBO(8, 12, 17, 0.12),
              blurRadius: 30,
              offset: Offset(0, 12),
            ),
          ],
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: switch (ref.watch(conversationsProvider)) {
            AsyncData(:final value) => [
              for (final item in value)
                _HistoryRow(item: item, onTap: () => onSelected(item.id)),
            ],
            AsyncError() => [
              _note(context, AppText.of(context).genericErrorMessage),
            ],
            // Still loading: the rows land with the list.
            _ => const [],
          },
        ),
      ),
    );
  }

  Widget _note(BuildContext context, String message) => Padding(
    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
    child: Text(
      message,
      style: SonoraText.tiny.copyWith(
        fontSize: 12,
        color: context.colors.text3,
      ),
    ),
  );
}

class _HistoryRow extends ConsumerWidget {
  const _HistoryRow({required this.item, required this.onTap});

  final ConversationSummary item;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.colors;
    final text = AppText.of(context);
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTap: onTap,
      child: Container(
        width: double.infinity,
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          spacing: 2,
          children: [
            Text(
              item.title ?? text.newChatTitle,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: SonoraText.artist.copyWith(color: colors.ink),
            ),
            Text(
              timeAgo(text, item.updatedAt, ref.watch(clockProvider)()),
              style: SonoraText.tiny.copyWith(
                fontSize: 12,
                color: colors.text3,
              ),
            ),
          ],
        ),
      ),
    );
  }
}
