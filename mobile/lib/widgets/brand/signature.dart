import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import 'brand_disc.dart';

/// The tagline with the brand disc, top right on welcome and login.
class Signature extends StatelessWidget {
  const Signature({this.twoLine = false, super.key});

  final bool twoLine;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Row(
      mainAxisSize: MainAxisSize.min,
      spacing: 10,
      children: [
        Text(
          twoLine ? text.taglineTwoLine : text.tagline,
          textAlign: TextAlign.right,
          style: SonoraText.tiny.copyWith(
            fontSize: 12,
            height: 1.25,
            color: colors.text2,
          ),
        ),
        const BrandDisc.plain(),
      ],
    );
  }
}
