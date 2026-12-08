import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/icons/icons.dart';

/// The generated profile as it first reads: statement, paragraphs, pencil.
class ReviewPanel extends StatelessWidget {
  const ReviewPanel({
    required this.statement,
    required this.body,
    required this.onEdit,
    super.key,
  });

  final String statement;
  final List<String> body;

  /// Null disables the edit button.
  final VoidCallback? onEdit;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Container(
      padding: const EdgeInsets.fromLTRB(22, 24, 22, 26),
      decoration: BoxDecoration(
        color: colors.surfacePanel,
        borderRadius: BorderRadius.circular(SonoraRadii.panel),
      ),
      child: Stack(
        clipBehavior: Clip.none,
        children: [
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Padding(
                // Clears the pencil sitting in the panel's top right corner.
                padding: const EdgeInsets.only(right: 30, bottom: 18),
                child: Text(
                  statement,
                  style: SonoraText.reviewStatement.copyWith(color: colors.ink),
                ),
              ),
              for (var i = 0; i < body.length; i++)
                Padding(
                  padding: EdgeInsets.only(
                    bottom: i == body.length - 1 ? 0 : 16,
                  ),
                  child: Text(
                    body[i],
                    style: SonoraText.body.copyWith(
                      fontSize: 15.5,
                      height: 1.45,
                      color: colors.text2,
                    ),
                  ),
                ),
            ],
          ),
          Positioned(
            top: -6,
            right: -4,
            child: Semantics(
              button: true,
              enabled: onEdit != null,
              label: AppText.of(context).editProfileLabel,
              child: Opacity(
                opacity: onEdit == null ? 0.35 : 1,
                child: GestureDetector(
                  behavior: HitTestBehavior.opaque,
                  onTap: onEdit,
                  child: SizedBox.square(
                    dimension: 44,
                    child: Center(
                      child: SonoraIcon(
                        SonoraGlyph.pencil,
                        size: 22,
                        color: colors.moss,
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
