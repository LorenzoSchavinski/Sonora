import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../state/profile_controller.dart';
import '../../../state/rewrite_dialog_provider.dart';
import '../../../widgets/buttons/link_button.dart';
import '../../../widgets/progress/rewrite_bars.dart';

/// Holds [child] behind a closable modal dialog while the profile is being
/// rewritten, since a library verdict can trigger the rewrite.
class RewriteBlocker extends ConsumerWidget {
  const RewriteBlocker({required this.child, super.key});

  final Widget child;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final rewriting = ref.watch(
      profileProvider.select((state) => state.valueOrNull?.rewriting ?? false),
    );
    final shown = rewriting && !ref.watch(rewriteDialogDismissedProvider);
    return PopScope(
      canPop: !shown,
      child: Stack(
        fit: StackFit.expand,
        children: [
          child,
          if (shown)
            TweenAnimationBuilder<double>(
              tween: Tween<double>(begin: 0, end: 1),
              duration: const Duration(milliseconds: 220),
              curve: SonoraCurves.easeOut,
              builder: (context, t, dialog) => Opacity(
                opacity: t,
                child: Stack(
                  fit: StackFit.expand,
                  children: [
                    const ModalBarrier(
                      dismissible: false,
                      color: Color.fromRGBO(8, 12, 17, 0.38),
                    ),
                    Center(
                      child: Transform.scale(
                        scale: 0.94 + 0.06 * t,
                        child: dialog,
                      ),
                    ),
                  ],
                ),
              ),
              child: _RewriteDialog(
                onClose: ref
                    .read(rewriteDialogDismissedProvider.notifier)
                    .dismiss,
              ),
            ),
        ],
      ),
    );
  }
}

class _RewriteDialog extends StatelessWidget {
  const _RewriteDialog({required this.onClose});

  final VoidCallback onClose;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: SonoraSpacing.gutter),
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 320),
        // Material: the dialog sits outside the screen's Scaffold.
        child: Material(
          type: MaterialType.transparency,
          child: Container(
            padding: const EdgeInsets.fromLTRB(24, 26, 24, 24),
            decoration: BoxDecoration(
              color: colors.surfaceInput,
              borderRadius: BorderRadius.circular(SonoraRadii.panel),
              boxShadow: const [
                BoxShadow(
                  color: Color.fromRGBO(8, 12, 17, 0.12),
                  blurRadius: 30,
                  offset: Offset(0, 12),
                ),
              ],
            ),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  text.rewritingProfileTitle,
                  textAlign: TextAlign.center,
                  style: SonoraText.sectionHeadline.copyWith(
                    fontSize: 24,
                    color: colors.ink,
                  ),
                ),
                const SizedBox(height: 8),
                Text(
                  text.rewritingLibraryMessage,
                  textAlign: TextAlign.center,
                  style: SonoraText.body.copyWith(
                    fontSize: 15,
                    color: colors.text2,
                  ),
                ),
                const SizedBox(height: 20),
                const RewriteBars(),
                const SizedBox(height: 20),
                LinkButton(label: text.rewritingDismiss, onPressed: onClose),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
