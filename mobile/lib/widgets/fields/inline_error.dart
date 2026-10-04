import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';

/// A form level error line, inset and spaced like the field level ones.
class InlineError extends StatelessWidget {
  const InlineError(this.message, {super.key});

  final String message;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(left: 4, top: 10),
      child: Text(
        message,
        style: SonoraText.tiny.copyWith(color: context.colors.error),
      ),
    );
  }
}
