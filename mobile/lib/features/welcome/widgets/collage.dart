import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';

/// Record sleeves that settle into place, bleeding 10 px past the gutter.
class WelcomeCollage extends StatefulWidget {
  const WelcomeCollage({super.key});

  @override
  State<WelcomeCollage> createState() => _WelcomeCollageState();
}

class _WelcomeCollageState extends State<WelcomeCollage>
    with SingleTickerProviderStateMixin {
  static const int _delay = 250;
  static const int _settle = 800;

  late final AnimationController _controller;

  static const Interval _entry = Interval(
    _delay / (_delay + _settle),
    1,
    curve: SonoraCurves.easeOut,
  );

  @override
  void initState() {
    super.initState();
    _controller = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: _delay + _settle),
    );
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!MediaQuery.disableAnimationsOf(context)) _controller.forward();
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final art = SizedBox(
      width: 320,
      height: 300,
      child: Image.asset(
        'assets/artwork/welcome_collage.png',
        fit: BoxFit.contain,
        alignment: Alignment.topRight,
        cacheWidth: (320 * MediaQuery.devicePixelRatioOf(context)).round(),
      ),
    );
    return Align(
      alignment: Alignment.centerRight,
      child: Transform.translate(
        offset: const Offset(10, 0),
        child: MediaQuery.disableAnimationsOf(context)
            ? art
            : RepaintBoundary(
                child: AnimatedBuilder(
                  animation: _controller,
                  builder: (context, child) {
                    final t = _entry.transform(_controller.value);
                    return Opacity(
                      opacity: t,
                      child: Transform.translate(
                        offset: Offset(0, 24 * (1 - t)),
                        child: Transform.rotate(
                          angle: -2 * math.pi / 180 * (1 - t),
                          child: Transform.scale(
                            scale: 0.96 + 0.04 * t,
                            child: child,
                          ),
                        ),
                      ),
                    );
                  },
                  child: art,
                ),
              ),
      ),
    );
  }
}
