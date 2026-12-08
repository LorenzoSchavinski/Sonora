import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';

/// The floating card a dropdown menu sits in, growing in from [origin], its
/// [rows] split by hairlines.
class DropdownPanel extends StatelessWidget {
  const DropdownPanel({required this.origin, required this.rows, super.key});

  final Alignment origin;
  final List<Widget> rows;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return TweenAnimationBuilder<double>(
      tween: Tween<double>(begin: 0, end: 1),
      duration: const Duration(milliseconds: 220),
      curve: SonoraCurves.easeOut,
      builder: (context, t, child) => Opacity(
        opacity: t,
        child: Transform.scale(
          scale: 0.94 + 0.06 * t,
          alignment: origin,
          child: child,
        ),
      ),
      child: Container(
        width: 250,
        padding: const EdgeInsets.all(8),
        decoration: BoxDecoration(
          color: colors.surfaceInput,
          border: Border.all(color: colors.divider),
          borderRadius: BorderRadius.circular(16),
          boxShadow: const [
            BoxShadow(
              color: Color.fromRGBO(8, 12, 17, 0.12),
              blurRadius: 30,
              offset: Offset(0, 12),
            ),
          ],
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final (index, row) in rows.indexed) ...[
              if (index > 0)
                Container(
                  height: 1,
                  width: double.infinity,
                  color: colors.divider,
                ),
              row,
            ],
          ],
        ),
      ),
    );
  }
}
