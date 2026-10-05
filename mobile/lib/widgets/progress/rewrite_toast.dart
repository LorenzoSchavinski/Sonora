import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/profile_controller.dart';
import '../../state/rewrite_dialog_provider.dart';
import 'rewrite_bars.dart';

/// App-wide notice pinned on top while a rewrite whose library dialog was
/// closed runs; taps around it reach the screen below.
class RewriteToast extends ConsumerWidget {
  const RewriteToast({super.key});

  static const _motion = Duration(milliseconds: 250);

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.colors;
    final rewriting = ref.watch(
      profileProvider.select((state) => state.valueOrNull?.rewriting ?? false),
    );
    // Not built between rewrites, so the looping bars stop with them.
    if (!rewriting) return const SizedBox.shrink();
    final shown = ref.watch(rewriteDialogDismissedProvider);
    return SafeArea(
      child: Align(
        alignment: Alignment.topCenter,
        child: Padding(
          padding: const EdgeInsets.only(top: 8),
          child: IgnorePointer(
            ignoring: !shown,
            child: AnimatedSlide(
              offset: shown ? Offset.zero : const Offset(0, -1.5),
              duration: _motion,
              curve: SonoraCurves.easeOut,
              child: AnimatedOpacity(
                opacity: shown ? 1 : 0,
                duration: _motion,
                curve: SonoraCurves.easeOut,
                // Absorbs taps on the pill itself; Material: it sits above the Navigator.
                child: AbsorbPointer(
                  child: Material(
                    type: MaterialType.transparency,
                    child: Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 16,
                        vertical: 10,
                      ),
                      decoration: BoxDecoration(
                        color: colors.surfaceInput,
                        borderRadius: BorderRadius.circular(SonoraRadii.pill),
                        boxShadow: const [
                          BoxShadow(
                            color: Color.fromRGBO(8, 12, 17, 0.12),
                            blurRadius: 18,
                            offset: Offset(0, 6),
                          ),
                        ],
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        spacing: 10,
                        children: [
                          const SizedBox(
                            height: 14,
                            child: FittedBox(child: RewriteBars()),
                          ),
                          Text(
                            AppText.of(context).rewritingProfileTitle,
                            style: SonoraText.tiny.copyWith(
                              fontSize: 14,
                              color: colors.ink,
                            ),
                          ),
                        ],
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
