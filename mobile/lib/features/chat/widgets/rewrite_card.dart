import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';

/// Stands in the transcript while the profile is being rewritten.
class RewriteCard extends StatefulWidget {
  const RewriteCard({super.key});

  @override
  State<RewriteCard> createState() => _RewriteCardState();
}

class _RewriteCardState extends State<RewriteCard>
    with SingleTickerProviderStateMixin {
  static const _bars = 5;

  late final AnimationController _controller;

  @override
  void initState() {
    super.initState();
    _controller = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 1100),
    );
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!MediaQuery.disableAnimationsOf(context)) _controller.repeat();
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return CustomPaint(
      painter: _DashedBorder(colors.controlBorder),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 14),
        child: Row(
          spacing: 14,
          children: [
            SizedBox(
              height: 20,
              child: RepaintBoundary(
                child: AnimatedBuilder(
                  animation: _controller,
                  builder: (context, _) => Row(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    mainAxisSize: MainAxisSize.min,
                    spacing: 3,
                    children: [
                      for (var i = 0; i < _bars; i++) _bar(colors.moss, i),
                    ],
                  ),
                ),
              ),
            ),
            Expanded(
              child: Text(
                AppText.of(context).rewritingProfileMessage,
                style: SonoraText.artist.copyWith(color: colors.text2),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _bar(Color color, int index) {
    final phase = (_controller.value + index * 0.12 / 1.1) % 1;
    final swell = (1 - math.cos(2 * math.pi * phase)) / 2;
    return Container(
      width: 3,
      height: 5 + 13 * swell,
      decoration: BoxDecoration(
        color: color,
        borderRadius: BorderRadius.circular(2),
      ),
    );
  }
}

class _DashedBorder extends CustomPainter {
  const _DashedBorder(this.color);

  static const _dash = 5.0;
  static const _gap = 4.0;

  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final outline = Path()
      ..addRRect(
        RRect.fromRectAndRadius(
          Rect.fromLTWH(0.5, 0.5, size.width - 1, size.height - 1),
          const Radius.circular(SonoraRadii.panel),
        ),
      );
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1;
    for (final metric in outline.computeMetrics()) {
      for (var start = 0.0; start < metric.length; start += _dash + _gap) {
        canvas.drawPath(
          metric.extractPath(start, math.min(start + _dash, metric.length)),
          paint,
        );
      }
    }
  }

  @override
  bool shouldRepaint(_DashedBorder oldDelegate) => oldDelegate.color != color;
}
