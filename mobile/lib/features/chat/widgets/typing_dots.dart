import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import 'message_bubble.dart';

/// The assistant's bubble while its reply is pending.
class TypingDots extends StatefulWidget {
  const TypingDots({super.key});

  @override
  State<TypingDots> createState() => _TypingDotsState();
}

class _TypingDotsState extends State<TypingDots>
    with SingleTickerProviderStateMixin {
  static const _cycle = Duration(milliseconds: 1200);
  static const _offsets = [0.0, 0.125, 0.25];

  late final AnimationController _controller;

  @override
  void initState() {
    super.initState();
    _controller = AnimationController(vsync: this, duration: _cycle);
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
    return Align(
      alignment: Alignment.centerLeft,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 14),
        decoration: BoxDecoration(
          color: colors.surfaceAssistant,
          borderRadius: bubbleRadius(fromUser: false),
        ),
        child: SizedBox(
          height: 20,
          child: RepaintBoundary(
            child: AnimatedBuilder(
              animation: _controller,
              builder: (context, _) => Row(
                mainAxisSize: MainAxisSize.min,
                spacing: 5,
                children: [
                  for (final offset in _offsets) _dot(colors.text3, offset),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _dot(Color color, double offset) {
    final phase = (_controller.value + offset) % 1;
    final lift = phase < 0.3
        ? phase / 0.3
        : phase < 0.6
        ? 1 - (phase - 0.3) / 0.3
        : 0.0;
    return Transform.translate(
      offset: Offset(0, -4 * lift),
      child: Container(
        width: 7,
        height: 7,
        decoration: BoxDecoration(
          color: color.withValues(alpha: 0.5 + 0.5 * lift),
          shape: BoxShape.circle,
        ),
      ),
    );
  }
}
