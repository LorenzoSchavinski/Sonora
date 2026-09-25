import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';

/// Fills the transcript area before the first turn.
class EmptyState extends StatelessWidget {
  const EmptyState({super.key});

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 30, vertical: 40),
      child: Center(
        child: Text(
          AppText.of(context).emptyStatePrompt,
          textAlign: TextAlign.center,
          style: SonoraText.body.copyWith(
            fontSize: 20,
            color: context.colors.text2,
          ),
        ),
      ),
    );
  }
}
