import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../widgets/fields/error_shake.dart';

/// A detail paragraph or taste value; a [controller] turns it into a field.
class EditableLine extends StatefulWidget {
  const EditableLine({
    required this.text,
    required this.style,
    required this.controller,
    this.error,
    this.maxLength,
    this.inputFormatters,
    super.key,
  });

  final String text;
  final TextStyle style;
  final TextEditingController? controller;
  final int? maxLength;
  final List<TextInputFormatter>? inputFormatters;

  /// Non null draws the error outline and a message below the field.
  final String? error;

  @override
  State<EditableLine> createState() => _EditableLineState();
}

class _EditableLineState extends State<EditableLine> {
  final FocusNode _focus = FocusNode();

  @override
  void initState() {
    super.initState();
    _focus.addListener(() => setState(() {}));
  }

  @override
  void dispose() {
    _focus.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final controller = widget.controller;
    if (controller == null) return Text(widget.text, style: widget.style);
    final colors = context.colors;
    final focused = _focus.hasFocus;
    final error = widget.error;
    final field = ErrorShake(
      error: error,
      child: CustomPaint(
        foregroundPainter: _OutlinePainter(
          color: error != null
              ? colors.error
              : focused
              ? colors.moss
              : colors.controlBorder,
          dashed: error == null && !focused,
        ),
        child: DecoratedBox(
          decoration: BoxDecoration(
            color: focused ? colors.surfaceInput : null,
            borderRadius: BorderRadius.circular(4),
          ),
          child: TextField(
            controller: controller,
            focusNode: _focus,
            maxLines: null,
            maxLength: widget.maxLength,
            inputFormatters: widget.inputFormatters,
            cursorColor: colors.moss,
            style: widget.style,
            decoration: InputDecoration(
              isCollapsed: true,
              border: InputBorder.none,
              counterStyle: SonoraText.tiny.copyWith(color: colors.text3),
            ),
          ),
        ),
      ),
    );
    if (error == null) return field;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        field,
        const SizedBox(height: 6),
        Padding(
          padding: const EdgeInsets.only(left: 4),
          child: Text(error, style: SonoraText.tiny.copyWith(color: colors.error)),
        ),
      ],
    );
  }
}

/// Painted 6 px outside the text box so the outline never shifts the text.
class _OutlinePainter extends CustomPainter {
  const _OutlinePainter({required this.color, required this.dashed});

  final Color color;
  final bool dashed;

  @override
  void paint(Canvas canvas, Size size) {
    final outline = RRect.fromRectAndRadius(
      Offset.zero & size,
      const Radius.circular(4),
    ).inflate(6);
    final paint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1
      ..color = color;
    if (!dashed) {
      canvas.drawRRect(outline, paint);
      return;
    }
    final path = Path()..addRRect(outline);
    for (final metric in path.computeMetrics()) {
      for (var start = 0.0; start < metric.length; start += 7) {
        canvas.drawPath(
          metric.extractPath(start, math.min(start + 4, metric.length)),
          paint,
        );
      }
    }
  }

  @override
  bool shouldRepaint(_OutlinePainter oldDelegate) =>
      oldDelegate.color != color || oldDelegate.dashed != dashed;
}
