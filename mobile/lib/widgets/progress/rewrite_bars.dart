import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';

/// Swelling bars that loop while the profile is being rewritten.
class RewriteBars extends StatefulWidget {
  const RewriteBars({super.key});

  @override
  State<RewriteBars> createState() => _RewriteBarsState();
}

class _RewriteBarsState extends State<RewriteBars>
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
    final color = context.colors.moss;
    return SizedBox(
      height: 20,
      child: RepaintBoundary(
        child: AnimatedBuilder(
          animation: _controller,
          builder: (context, _) => Row(
            crossAxisAlignment: CrossAxisAlignment.end,
            mainAxisSize: MainAxisSize.min,
            spacing: 3,
            children: [for (var i = 0; i < _bars; i++) _bar(color, i)],
          ),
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
