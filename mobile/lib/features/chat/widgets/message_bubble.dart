import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/buttons/link_button.dart';

/// Rounded on every corner but the tail, which sits on the speaker's side.
BorderRadius bubbleRadius({required bool fromUser}) => BorderRadius.only(
  topLeft: const Radius.circular(SonoraRadii.bubble),
  topRight: const Radius.circular(SonoraRadii.bubble),
  bottomLeft: Radius.circular(
    fromUser ? SonoraRadii.bubble : SonoraRadii.bubbleTail,
  ),
  bottomRight: Radius.circular(
    fromUser ? SonoraRadii.bubbleTail : SonoraRadii.bubble,
  ),
);

class MessageBubble extends StatelessWidget {
  /// [onRetry] switches the bubble to the outage variant with an inline link.
  const MessageBubble({
    required this.text,
    required this.fromUser,
    this.onRetry,
    super.key,
  });

  final String text;
  final bool fromUser;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final retry = onRetry;
    final style = SonoraText.bubble.copyWith(color: colors.ink);
    return LayoutBuilder(
      builder: (context, constraints) => Align(
        alignment: fromUser ? Alignment.centerRight : Alignment.centerLeft,
        child: ConstrainedBox(
          constraints: BoxConstraints(maxWidth: constraints.maxWidth * 0.78),
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 14),
            decoration: BoxDecoration(
              color: retry != null
                  ? Colors.transparent
                  : fromUser
                  ? colors.surfaceUser
                  : colors.surfaceAssistant,
              border: retry == null ? null : Border.all(color: colors.error),
              borderRadius: bubbleRadius(fromUser: fromUser),
            ),
            child: retry == null
                ? Text(text, style: style)
                : Text.rich(
                    TextSpan(
                      children: [
                        TextSpan(text: text),
                        WidgetSpan(
                          alignment: PlaceholderAlignment.middle,
                          child: Padding(
                            padding: const EdgeInsets.only(left: 6),
                            child: LinkButton(
                              label: AppText.of(context).retryLabel,
                              onPressed: retry,
                            ),
                          ),
                        ),
                      ],
                    ),
                    style: style,
                  ),
          ),
        ),
      ),
    );
  }
}
