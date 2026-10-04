import 'package:flutter/material.dart';

/// Shakes [child] once each time [error] turns into a new message.
class ErrorShake extends StatefulWidget {
  const ErrorShake({required this.error, required this.child, super.key});

  final String? error;
  final Widget child;

  @override
  State<ErrorShake> createState() => _ErrorShakeState();
}

class _ErrorShakeState extends State<ErrorShake>
    with SingleTickerProviderStateMixin {
  static final Animatable<double> _offsets =
      TweenSequence<double>(<TweenSequenceItem<double>>[
        TweenSequenceItem<double>(
          tween: Tween<double>(begin: 0, end: -4),
          weight: 25,
        ),
        TweenSequenceItem<double>(
          tween: Tween<double>(begin: -4, end: 4),
          weight: 50,
        ),
        TweenSequenceItem<double>(
          tween: Tween<double>(begin: 4, end: 0),
          weight: 25,
        ),
      ]);

  late final AnimationController _shake = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 300),
  );

  @override
  void didUpdateWidget(ErrorShake oldWidget) {
    super.didUpdateWidget(oldWidget);
    final error = widget.error;
    if (error != null &&
        error != oldWidget.error &&
        !MediaQuery.disableAnimationsOf(context)) {
      _shake.forward(from: 0);
    }
  }

  @override
  void dispose() {
    _shake.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: _shake,
    builder: (context, child) => Transform.translate(
      offset: Offset(_offsets.evaluate(_shake), 0),
      child: child,
    ),
    child: widget.child,
  );
}
