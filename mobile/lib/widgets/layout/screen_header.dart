import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../l10n/generated/app_localizations.dart';
import '../icons/icons.dart';

/// Top bar of every screen: an optional back arrow, a title, an optional aside.
class ScreenHeader extends StatelessWidget {
  const ScreenHeader({
    required this.title,
    this.onBack,
    this.trailing,
    this.titleGap = 10,
    super.key,
  });

  final Widget title;
  final VoidCallback? onBack;
  final Widget? trailing;

  /// Space between the back chevron and the title, tighter on the detail header.
  final double titleGap;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: SonoraSpacing.s8),
      child: SizedBox(
        height: 44,
        child: Row(
          children: [
            Expanded(
              child: Row(
                spacing: titleGap,
                children: [
                  if (onBack != null) _BackButton(onBack!),
                  // A long title ellipsizes rather than wrapping out of the 44 px row.
                  Flexible(
                    child: DefaultTextStyle.merge(
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      child: title,
                    ),
                  ),
                ],
              ),
            ),
            if (trailing != null) ...[const SizedBox(width: 16), trailing!],
          ],
        ),
      ),
    );
  }
}

class _BackButton extends StatelessWidget {
  const _BackButton(this.onPressed);

  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      button: true,
      label: AppText.of(context).backLabel,
      child: SizedBox(
        width: 32,
        height: 44,
        // The 44 px tap target hangs 12 px into the gutter without pushing the title.
        child: OverflowBox(
          maxWidth: 44,
          alignment: Alignment.centerRight,
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: onPressed,
            child: const SizedBox(
              width: 44,
              height: 44,
              child: Center(child: SonoraIcon(SonoraGlyph.back, size: 22)),
            ),
          ),
        ),
      ),
    );
  }
}
