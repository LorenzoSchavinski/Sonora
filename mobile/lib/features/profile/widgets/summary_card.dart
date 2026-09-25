import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/icons/icons.dart';

/// Profile at a glance, opening the detail screen.
class SummaryCard extends StatelessWidget {
  const SummaryCard({required this.statement, required this.onTap, super.key});

  final String statement;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Semantics(
      button: true,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: onTap,
        child: ClipRRect(
          borderRadius: BorderRadius.circular(16),
          child: ColoredBox(
            color: colors.surfacePanel,
            child: IntrinsicHeight(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const _VinylStrip(),
                  Expanded(
                    child: Padding(
                      padding: const EdgeInsets.fromLTRB(16, 18, 10, 16),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            statement,
                            maxLines: 3,
                            overflow: TextOverflow.ellipsis,
                            style: SonoraText.summaryStatement.copyWith(
                              color: colors.ink,
                            ),
                          ),
                          const SizedBox(height: 10),
                          Text(
                            text.summaryCardLead,
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: SonoraText.body.copyWith(
                              fontSize: 14.5,
                              height: 1.35,
                              color: colors.text3,
                            ),
                          ),
                          const SizedBox(height: 18),
                          Row(
                            mainAxisAlignment: MainAxisAlignment.spaceBetween,
                            children: [
                              Text(
                                text.viewFullProfileLabel,
                                style: SonoraText.body.copyWith(
                                  color: colors.ink,
                                ),
                              ),
                              SonoraIcon(
                                SonoraGlyph.chevronRight,
                                size: 18,
                                color: colors.ink,
                              ),
                            ],
                          ),
                        ],
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Record artwork pulled left so only its label edge shows. The art is
/// positioned so it never lends the card its own height.
class _VinylStrip extends StatelessWidget {
  const _VinylStrip();

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: 108,
      child: ColoredBox(
        color: context.colors.vinylBg,
        child: ClipRect(
          child: Stack(
            children: [
              Positioned(
                left: -108,
                top: 0,
                bottom: 0,
                width: 250,
                child: OverflowBox(
                  minHeight: 250,
                  maxHeight: 250,
                  child: Image.asset(
                    'assets/artwork/profile_record.png',
                    width: 250,
                    height: 250,
                    cacheWidth: (250 * MediaQuery.devicePixelRatioOf(context))
                        .round(),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
