import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';

/// Staggered entrance: fade and 14 px rise, delayed by the item's position.
class RiseIn extends StatefulWidget {
  const RiseIn({required this.index, required this.child, super.key});

  final int index;
  final Widget child;

  @override
  State<RiseIn> createState() => _RiseInState();
}

class _RiseInState extends State<RiseIn> with SingleTickerProviderStateMixin {
  static const int _rise = 550;

  late final int _delay = 80 + widget.index * 70;
  late final AnimationController _controller;
  late final CurvedAnimation _entry;

  @override
  void initState() {
    super.initState();
    // Created eagerly, not lazily: build() skips both when animations are off,
    // and a lazy late field would then try to make a ticker during dispose().
    _controller = AnimationController(
      vsync: this,
      duration: Duration(milliseconds: _delay + _rise),
    );
    _entry = CurvedAnimation(
      parent: _controller,
      curve: Interval(
        _delay / (_delay + _rise),
        1,
        curve: SonoraCurves.easeOut,
      ),
    );
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!MediaQuery.disableAnimationsOf(context) && !_controller.isAnimating) {
      _controller.forward();
    }
  }

  @override
  void dispose() {
    _entry.dispose();
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (MediaQuery.disableAnimationsOf(context)) return widget.child;
    return RepaintBoundary(
      child: AnimatedBuilder(
        animation: _entry,
        builder: (context, child) => Opacity(
          opacity: _entry.value,
          child: Transform.translate(
            offset: Offset(0, 14 * (1 - _entry.value)),
            child: child,
          ),
        ),
        child: widget.child,
      ),
    );
  }
}
