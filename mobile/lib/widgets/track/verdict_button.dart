import 'package:flutter/material.dart';

import '../../api/models/recommendation.dart';
import '../../app/theme/tokens.dart';
import '../../l10n/generated/app_localizations.dart';
import '../icons/icons.dart';

/// The like or dislike button of a track.
class VerdictButton extends StatelessWidget {
  const VerdictButton({
    required this.sentiment,
    required this.pressed,
    required this.onTap,
    super.key,
  });

  final Sentiment sentiment;
  final bool pressed;

  /// Null while a verdict write elsewhere blocks this one.
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    final (glyph, label, turns) = switch (sentiment) {
      Sentiment.positive => (SonoraGlyph.like, text.likeLabel, -8 / 360),
      Sentiment.negative => (SonoraGlyph.dislike, text.dislikeLabel, 8 / 360),
    };
    return Semantics(
      button: true,
      label: label,
      selected: pressed,
      child: Opacity(
        opacity: onTap == null ? 0.35 : 1,
        child: GestureDetector(
          onTap: onTap,
          child: SizedBox(
            width: 44,
            height: 44,
            child: Center(
              child: AnimatedContainer(
                width: 40,
                height: 40,
                duration: const Duration(milliseconds: 200),
                decoration: BoxDecoration(
                  color: pressed ? colors.moss : Colors.transparent,
                  border: Border.all(color: pressed ? colors.moss : colors.ink),
                  shape: BoxShape.circle,
                ),
                child: Center(
                  // Tilts once the verdict is set.
                  child: AnimatedRotation(
                    turns: pressed ? turns : 0,
                    duration: const Duration(milliseconds: 250),
                    curve: SonoraCurves.spring,
                    child: AnimatedScale(
                      scale: pressed ? 1.1 : 1,
                      duration: const Duration(milliseconds: 250),
                      curve: SonoraCurves.spring,
                      child: SonoraIcon(
                        glyph,
                        size: 18,
                        color: pressed ? colors.onMoss : colors.ink,
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
