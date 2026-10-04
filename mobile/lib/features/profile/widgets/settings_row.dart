import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../widgets/icons/icons.dart';

/// Tappable settings line; a [value] shows the current choice with a chevron.
class SettingsRow extends StatelessWidget {
  const SettingsRow({
    required this.glyph,
    required this.label,
    required this.onTap,
    this.value,
    super.key,
  });

  final SonoraGlyph glyph;
  final String label;
  final VoidCallback onTap;
  final String? value;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final value = this.value;
    return Semantics(
      button: true,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: onTap,
        child: Row(
          spacing: 16,
          children: [
            Container(
              width: 52,
              height: 52,
              decoration: BoxDecoration(
                color: colors.surfaceTile,
                borderRadius: BorderRadius.circular(12),
              ),
              child: Center(
                child: SonoraIcon(glyph, size: 24, color: colors.moss),
              ),
            ),
            Expanded(
              child: Text(
                label,
                style: SonoraText.body.copyWith(color: colors.ink),
              ),
            ),
            if (value != null) ...[
              Text(
                value,
                style: SonoraText.body.copyWith(
                  fontSize: 16,
                  color: colors.text2,
                ),
              ),
              SonoraIcon(SonoraGlyph.chevronRight, size: 18, color: colors.ink),
            ],
          ],
        ),
      ),
    );
  }
}
