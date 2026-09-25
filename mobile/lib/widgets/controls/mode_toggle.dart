import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';

/// Small uppercase segmented control on canvas, used for simple / advanced.
class ModeToggle extends StatelessWidget {
  const ModeToggle({
    required this.labels,
    required this.index,
    required this.onChanged,
    super.key,
  });

  final List<String> labels;
  final int index;
  final ValueChanged<int> onChanged;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Container(
      padding: const EdgeInsets.all(3),
      decoration: BoxDecoration(
        color: colors.canvas,
        border: Border.all(color: colors.controlBorder),
        borderRadius: BorderRadius.circular(SonoraRadii.pill),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          for (var i = 0; i < labels.length; i++)
            GestureDetector(
              onTap: () {
                FocusManager.instance.primaryFocus?.unfocus();
                onChanged(i);
              },
              child: AnimatedContainer(
                duration: const Duration(milliseconds: 250),
                padding: const EdgeInsets.symmetric(
                  horizontal: 12,
                  vertical: 6,
                ),
                decoration: BoxDecoration(
                  color: i == index ? colors.surfaceUser : Colors.transparent,
                  borderRadius: BorderRadius.circular(SonoraRadii.pill),
                ),
                child: AnimatedDefaultTextStyle(
                  duration: const Duration(milliseconds: 250),
                  style: SonoraText.tasteLabel.copyWith(
                    fontWeight: FontWeight.w400,
                    letterSpacing: 1.2,
                    color: i == index ? colors.ink : colors.text2,
                  ),
                  child: Text(labels[i].toUpperCase()),
                ),
              ),
            ),
        ],
      ),
    );
  }
}
