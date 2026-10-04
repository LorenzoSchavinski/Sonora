import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';

/// Outlined pill track whose inset thumb slides under the selected segment.
class SlidingPill extends StatelessWidget {
  const SlidingPill({
    required this.count,
    required this.index,
    required this.onChanged,
    required this.segmentBuilder,
    required this.inset,
    required this.height,
    required this.slide,
    this.shadows,
    super.key,
  });

  final int count;
  final int index;
  final ValueChanged<int> onChanged;
  final IndexedWidgetBuilder segmentBuilder;
  final double inset;
  final double height;
  final Duration slide;
  final List<BoxShadow>? shadows;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Container(
      padding: EdgeInsets.all(inset),
      decoration: BoxDecoration(
        color: colors.surfaceInput,
        border: Border.all(color: colors.controlBorder),
        borderRadius: BorderRadius.circular(SonoraRadii.pill),
        boxShadow: shadows,
      ),
      child: SizedBox(
        height: height,
        child: Stack(
          fit: StackFit.expand,
          children: [
            AnimatedAlign(
              alignment: Alignment(-1 + 2 * index / (count - 1), 0),
              duration: slide,
              curve: SonoraCurves.easeOut,
              child: FractionallySizedBox(
                widthFactor: 1 / count,
                heightFactor: 1,
                child: DecoratedBox(
                  decoration: BoxDecoration(
                    color: colors.surfaceUser,
                    borderRadius: BorderRadius.circular(SonoraRadii.pill),
                  ),
                ),
              ),
            ),
            Row(
              children: [
                for (var i = 0; i < count; i++)
                  Expanded(
                    child: GestureDetector(
                      behavior: HitTestBehavior.opaque,
                      onTap: () => onChanged(i),
                      child: segmentBuilder(context, i),
                    ),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
