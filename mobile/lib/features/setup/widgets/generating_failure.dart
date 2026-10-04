import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/buttons/primary_button.dart';

/// Shown when the profile call comes back empty handed.
class GeneratingFailure extends StatelessWidget {
  const GeneratingFailure({
    required this.message,
    required this.onRetry,
    super.key,
  });

  final String message;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Padding(
      padding: const EdgeInsets.only(top: 120),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        spacing: SonoraSpacing.s16,
        children: [
          Text(
            text.generatingFailureTitle,
            style: SonoraText.pageHeadline.copyWith(color: colors.ink),
          ),
          Text(message, style: SonoraText.body.copyWith(color: colors.text2)),
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: PrimaryButton(
              label: text.retryLabel,
              trailingArrow: true,
              onPressed: onRetry,
            ),
          ),
        ],
      ),
    );
  }
}
