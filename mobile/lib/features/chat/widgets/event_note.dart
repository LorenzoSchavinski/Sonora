import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';

/// Centered transcript note, e.g. "profile updated · v3".
class EventNote extends StatelessWidget {
  const EventNote({required this.text, super.key});

  final String text;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        mainAxisAlignment: MainAxisAlignment.center,
        spacing: 8,
        children: [
          Container(
            width: 6,
            height: 6,
            decoration: BoxDecoration(
              color: colors.moss,
              shape: BoxShape.circle,
            ),
          ),
          Text(text, style: SonoraText.tiny.copyWith(color: colors.text3)),
        ],
      ),
    );
  }
}
