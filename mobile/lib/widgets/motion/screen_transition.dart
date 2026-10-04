import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme/tokens.dart';

/// Route page with the screen transition: 28 px slide and fade, mirrored when going back.
CustomTransitionPage<void> sonoraPage({
  required Widget child,
  LocalKey? key,
  bool back = false,
}) {
  return CustomTransitionPage<void>(
    key: key,
    transitionDuration: const Duration(milliseconds: 420),
    transitionsBuilder: (context, animation, secondaryAnimation, child) {
      if (MediaQuery.disableAnimationsOf(context)) return child;
      return AnimatedBuilder(
        animation: animation,
        builder: (context, child) {
          final t = SonoraCurves.easeOut.transform(animation.value);
          return Opacity(
            opacity: t,
            child: Transform.translate(
              offset: Offset((back ? -28 : 28) * (1 - t), 0),
              child: child,
            ),
          );
        },
        child: child,
      );
    },
    child: child,
  );
}
