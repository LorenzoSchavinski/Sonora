import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';

/// The drawn record: concentric grooves around a canvas spindle, spinning slowly.
class BrandDisc extends StatefulWidget {
  const BrandDisc({
    this.size = 26,
    this.spin = const Duration(seconds: 9),
    super.key,
  });

  final double size;
  final Duration spin;

  @override
  State<BrandDisc> createState() => _BrandDiscState();
}

class _BrandDiscState extends State<BrandDisc>
    with SingleTickerProviderStateMixin {
  late final AnimationController _controller = AnimationController(
    vsync: this,
    duration: widget.spin,
  );

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (MediaQuery.disableAnimationsOf(context)) {
      _controller.stop();
    } else if (!_controller.isAnimating) {
      _controller.repeat();
    }
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return RepaintBoundary(
      child: RotationTransition(
        turns: _controller,
        child: CustomPaint(
          size: Size.square(widget.size),
          painter: _DiscPainter(
            record: colors.record,
            groove: colors.discGroove,
            spindle: colors.canvas,
          ),
        ),
      ),
    );
  }
}

class _DiscPainter extends CustomPainter {
  const _DiscPainter({
    required this.record,
    required this.groove,
    required this.spindle,
  });

  final Color record;
  final Color groove;
  final Color spindle;

  @override
  void paint(Canvas canvas, Size size) {
    final radius = size.width / 2;
    final unit = radius / 13;
    final center = Offset(radius, radius);
    canvas.drawCircle(center, radius, Paint()..color = record);
    final grooveStroke = Paint()
      ..color = groove
      ..style = PaintingStyle.stroke
      ..strokeWidth = unit;
    canvas.drawCircle(center, 6.5 * unit, grooveStroke);
    canvas.drawCircle(center, 9.5 * unit, grooveStroke);
    canvas.drawCircle(center, 2.5 * unit, Paint()..color = spindle);
    canvas.drawCircle(
      center,
      radius - unit / 2,
      Paint()
        ..color = const Color(0x26000000)
        ..style = PaintingStyle.stroke
        ..strokeWidth = unit,
    );
  }

  @override
  bool shouldRepaint(_DiscPainter oldDelegate) =>
      oldDelegate.record != record ||
      oldDelegate.groove != groove ||
      oldDelegate.spindle != spindle;
}
