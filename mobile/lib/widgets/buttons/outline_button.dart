import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';

class OutlineButton extends StatelessWidget {
  const OutlineButton({
    required this.label,
    required this.onPressed,
    this.small = false,
    super.key,
  });

  final String label;
  final VoidCallback? onPressed;
  final bool small;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Semantics(
      button: true,
      child: GestureDetector(
        onTap: onPressed,
        child: Opacity(
          opacity: onPressed == null ? 0.5 : 1,
          child: Container(
            height: small ? 42 : 56,
            width: small ? null : double.infinity,
            padding: small ? const EdgeInsets.symmetric(horizontal: 20) : null,
            decoration: BoxDecoration(
              color: colors.surfaceInput,
              border: Border.all(color: colors.controlBorder),
              borderRadius: BorderRadius.circular(SonoraRadii.pill),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                Flexible(
                  child: Text(
                    label,
                    overflow: TextOverflow.ellipsis,
                    style: SonoraText.button.copyWith(
                      fontSize: small ? 15 : 18,
                      color: colors.ink,
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
