import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/brand/wordmark.dart';
import '../../../widgets/icons/icons.dart';

/// Wordmark and history chevron as one tap target, new conversation on the right.
class ChatHeader extends StatelessWidget {
  const ChatHeader({
    required this.menuOpen,
    required this.onToggleMenu,
    required this.onNewConversation,
    super.key,
  });

  final bool menuOpen;
  final VoidCallback onToggleMenu;

  /// Null while a send is in flight: the control goes inert and dims.
  final VoidCallback? onNewConversation;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return SizedBox(
      height: 44,
      child: Row(
        mainAxisAlignment: MainAxisAlignment.spaceBetween,
        children: [
          Semantics(
            button: true,
            child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onTap: onToggleMenu,
              child: Row(
                mainAxisSize: MainAxisSize.min,
                spacing: 10,
                children: [
                  const Wordmark(),
                  AnimatedRotation(
                    turns: menuOpen ? 0.5 : 0,
                    duration: const Duration(milliseconds: 300),
                    curve: SonoraCurves.easeOut,
                    child: const SonoraIcon(SonoraGlyph.chevronDown, size: 20),
                  ),
                ],
              ),
            ),
          ),
          Semantics(
            button: true,
            label: AppText.of(context).newConversationLabel,
            child: Opacity(
              opacity: onNewConversation == null ? 0.4 : 1,
              child: GestureDetector(
                onTap: onNewConversation,
                child: Container(
                  width: 44,
                  height: 44,
                  decoration: BoxDecoration(
                    color: colors.surfaceUser,
                    shape: BoxShape.circle,
                  ),
                  child: const Center(
                    child: SonoraIcon(SonoraGlyph.plus, size: 22),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
