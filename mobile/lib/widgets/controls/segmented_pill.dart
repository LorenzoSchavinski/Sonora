import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../icons/icons.dart';
import 'sliding_pill.dart';

class SegmentOption {
  const SegmentOption(this.glyph, this.label);

  final SonoraGlyph glyph;
  final String label;
}

class SegmentedPill extends StatelessWidget {
  const SegmentedPill({
    required this.options,
    required this.index,
    required this.onChanged,
    super.key,
  });

  final List<SegmentOption> options;
  final int index;
  final ValueChanged<int> onChanged;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return SlidingPill(
      count: options.length,
      index: index,
      onChanged: onChanged,
      inset: 5,
      height: 48,
      slide: const Duration(milliseconds: 350),
      segmentBuilder: (context, i) => TweenAnimationBuilder<Color?>(
        tween: ColorTween(end: i == index ? colors.ink : colors.text2),
        duration: const Duration(milliseconds: 250),
        builder: (context, color, _) => FittedBox(
          fit: BoxFit.scaleDown,
          child: Row(
            mainAxisAlignment: MainAxisAlignment.center,
            spacing: 8,
            children: [
              SonoraIcon(options[i].glyph, size: 20, color: color!),
              Text(
                options[i].label,
                style: SonoraText.segment.copyWith(color: color),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
