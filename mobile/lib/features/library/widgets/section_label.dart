import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';

/// The date heading above one section of the grid.
class SectionLabel extends StatelessWidget {
  const SectionLabel(this.label, {super.key});

  final String label;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(top: 18, bottom: 12),
      child: Text(
        label.toUpperCase(),
        style: SonoraText.tasteLabel.copyWith(color: context.colors.moss),
      ),
    );
  }
}
