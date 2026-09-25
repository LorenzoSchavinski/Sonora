import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/icons/icons.dart';

/// Switches the detail screen in and out of edit mode.
class EditPill extends StatelessWidget {
  const EditPill({
    required this.editing,
    required this.enabled,
    required this.onPressed,
    this.busy = false,
    super.key,
  });

  final bool editing;
  final bool enabled;
  final VoidCallback onPressed;

  /// Save in flight: the glyph becomes a spinner and taps are ignored.
  final bool busy;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    final content = editing ? colors.onMoss : colors.moss;
    final tappable = enabled && !busy;
    return Semantics(
      button: true,
      enabled: tappable,
      child: Opacity(
        opacity: enabled ? 1 : 0.35,
        child: GestureDetector(
          behavior: HitTestBehavior.opaque,
          onTap: tappable ? onPressed : null,
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 200),
            height: 40,
            padding: const EdgeInsets.symmetric(horizontal: 18),
            decoration: BoxDecoration(
              color: editing ? colors.moss : colors.surfaceTile,
              border: Border.all(
                color: editing ? colors.moss : colors.controlBorder,
              ),
              borderRadius: BorderRadius.circular(SonoraRadii.pill),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              spacing: 8,
              children: [
                if (busy)
                  SizedBox.square(
                    dimension: 16,
                    child: CircularProgressIndicator(
                      strokeWidth: 2,
                      color: content,
                    ),
                  )
                else
                  SonoraIcon(SonoraGlyph.pencil, size: 16, color: content),
                Text(
                  editing ? text.doneLabel : text.editProfileLabel,
                  style: SonoraText.body.copyWith(fontSize: 16, color: content),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
