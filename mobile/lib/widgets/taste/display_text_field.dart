import 'package:flutter/material.dart';

import '../../app/input_limits.dart';
import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';

/// One plain paragraph field holding the raw display text.
class DisplayTextField extends StatelessWidget {
  const DisplayTextField({required this.controller, super.key});

  final TextEditingController controller;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Container(
      constraints: const BoxConstraints(minHeight: 150),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
      decoration: BoxDecoration(
        color: colors.canvas,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: colors.controlBorder),
      ),
      child: TextField(
        controller: controller,
        maxLines: null,
        maxLength: displayTextMaxLength,
        cursorColor: colors.moss,
        style: SonoraText.body.copyWith(
          fontSize: 16,
          height: 1.35,
          color: colors.ink,
        ),
        decoration: InputDecoration(
          isCollapsed: true,
          border: InputBorder.none,
          counterStyle: SonoraText.explanation.copyWith(color: colors.text3),
        ),
      ),
    );
  }
}
