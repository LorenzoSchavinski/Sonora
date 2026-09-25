import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';

/// Send time under the user's bubble.
class TimeStamp extends StatelessWidget {
  const TimeStamp({required this.text, super.key});

  final String text;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(top: 8, right: 6),
      child: Align(
        alignment: Alignment.centerRight,
        child: Text(
          text,
          style: SonoraText.tiny.copyWith(color: context.colors.text3),
        ),
      ),
    );
  }
}
