import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/profile_controller.dart';
import '../../widgets/brand/wordmark.dart';
import '../../widgets/buttons/primary_button.dart';
import '../../widgets/layout/screen_header.dart';
import '../../widgets/motion/rise_in.dart';
import '../profile/widgets/profile_editor.dart';
import 'widgets/review_banner.dart';
import 'widgets/review_panel.dart';

/// First look at a freshly generated profile.
class ReviewScreen extends ConsumerWidget {
  const ReviewScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.colors;
    final text = AppText.of(context);
    final profileState = ref.watch(profileProvider).requireValue;
    final presentation = profileState.profile!.presentation;
    // First-review is the only way here; back must not exit past it.
    return PopScope(
      canPop: false,
      child: Scaffold(
        body: Padding(
          padding: SonoraSpacing.screenPadding(context),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const RiseIn(
                index: 0,
                child: ScreenHeader(title: Wordmark(small: true)),
              ),
              Expanded(
                child: SingleChildScrollView(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      const SizedBox(height: 36),
                      RiseIn(
                        index: 1,
                        child: Text(
                          text.reviewHeadline,
                          style: SonoraText.pageHeadline.copyWith(
                            fontSize: 38,
                            color: colors.ink,
                          ),
                        ),
                      ),
                      const SizedBox(height: 22),
                      const RiseIn(index: 2, child: ReviewBanner()),
                      const SizedBox(height: 12),
                      RiseIn(
                        index: 3,
                        child: ReviewPanel(
                          statement: presentation.statement,
                          body: presentation.body,
                          onEdit: profileState.rewriting
                              ? null
                              : () => showProfileEditor(context, ref),
                        ),
                      ),
                      const SizedBox(height: 22),
                      RiseIn(
                        index: 5,
                        child: PrimaryButton(
                          label: text.reviewCta,
                          trailingArrow: true,
                          onPressed: () {
                            ref.read(profileProvider.notifier).markReviewed();
                            context.go('/chat');
                          },
                        ),
                      ),
                    ],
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
