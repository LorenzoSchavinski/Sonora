import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../widgets/brand/signature.dart';
import '../../widgets/brand/wordmark.dart';
import '../../widgets/buttons/link_button.dart';
import '../../widgets/buttons/primary_button.dart';
import '../../widgets/icons/icons.dart';
import '../../widgets/layout/screen_header.dart';
import '../../widgets/motion/rise_in.dart';
import 'widgets/collage.dart';

class WelcomeScreen extends StatelessWidget {
  const WelcomeScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Scaffold(
      body: Padding(
        padding: EdgeInsets.only(
          top: SonoraSpacing.screenPadding(context).top,
          bottom: SonoraSpacing.screenPadding(context).bottom,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            const Padding(
              padding: EdgeInsets.symmetric(horizontal: SonoraSpacing.gutter),
              child: RiseIn(
                index: 0,
                child: ScreenHeader(
                  title: Wordmark(),
                  trailing: Signature(twoLine: true),
                ),
              ),
            ),
            Expanded(
              child: SingleChildScrollView(
                padding: const EdgeInsets.symmetric(
                  horizontal: SonoraSpacing.gutter,
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    RiseIn(
                      index: 1,
                      child: Padding(
                        padding: const EdgeInsets.only(top: 30),
                        child: Text(
                          text.welcomeHeadline,
                          style: SonoraText.welcomeHeadline.copyWith(
                            color: colors.ink,
                          ),
                        ),
                      ),
                    ),
                    const WelcomeCollage(),
                    RiseIn(
                      index: 4,
                      child: Padding(
                        padding: const EdgeInsets.fromLTRB(0, 14, 0, 22),
                        child: Text(
                          text.welcomeSubtitle,
                          textAlign: TextAlign.center,
                          style: SonoraText.body.copyWith(
                            height: 1.4,
                            color: colors.textStrong,
                          ),
                        ),
                      ),
                    ),
                    RiseIn(
                      index: 5,
                      child: PrimaryButton(
                        label: text.welcomeCta,
                        leadingGlyph: SonoraGlyph.play,
                        onPressed: () => context.go('/setup'),
                      ),
                    ),
                    RiseIn(
                      index: 6,
                      child: Padding(
                        padding: const EdgeInsets.only(top: 18),
                        child: Center(
                          child: LinkButton(
                            label: text.signInLabel,
                            onPressed: () => context.go('/login'),
                          ),
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
