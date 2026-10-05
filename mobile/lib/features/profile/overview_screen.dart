import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/profile_controller.dart';
import '../../widgets/brand/wordmark.dart';
import '../../widgets/controls/bottom_nav.dart';
import '../../widgets/layout/screen_header.dart';
import '../../widgets/layout/screen_loading.dart';
import '../../widgets/motion/rise_in.dart';
import 'widgets/language_row.dart';
import 'widgets/logout_row.dart';
import 'widgets/service_tiles.dart';
import 'widgets/summary_card.dart';
import 'widgets/theme_row.dart';

/// Profile home: the summary, the listening service and the app settings.
class ProfileOverviewScreen extends ConsumerWidget {
  const ProfileOverviewScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.colors;
    final text = AppText.of(context);
    final profileState = ref.watch(profileProvider);
    if (profileState.isLoading) return const ScreenLoading();
    final profile = profileState.value?.profile;
    // The router sends a session without a profile to /setup.
    if (profile == null) return const ScreenLoading();
    final rewriting = profileState.requireValue.rewriting;
    final savingCatalog = profileState.requireValue.savingCatalog;
    return Scaffold(
      body: Padding(
        padding: SonoraSpacing.screenPaddingWithNav(context),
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
                    const SizedBox(height: 30),
                    RiseIn(
                      index: 1,
                      child: Text(
                        text.overviewHeadline,
                        style: SonoraText.pageHeadline.copyWith(
                          color: colors.ink,
                        ),
                      ),
                    ),
                    const SizedBox(height: 22),
                    RiseIn(
                      index: 2,
                      child: SummaryCard(
                        statement: profile.presentation.statement,
                        onTap: () => context.push('/profile/detail'),
                      ),
                    ),
                    const SizedBox(height: 32),
                    RiseIn(
                      index: 3,
                      child: _Section(
                        title: text.serviceSectionTitle,
                        lead: text.serviceSectionLead,
                        gap: 16,
                        child: _WriteLock(
                          locked: rewriting || savingCatalog,
                          child: ServiceTiles(
                            selected: profile.preferredCatalog,
                            onSelected: (service) => ref
                                .read(profileProvider.notifier)
                                .setCatalog(service),
                          ),
                        ),
                      ),
                    ),
                    const SizedBox(height: 26),
                    RiseIn(
                      index: 4,
                      child: Container(
                        height: 1,
                        width: double.infinity,
                        color: colors.divider,
                      ),
                    ),
                    const SizedBox(height: 32),
                    RiseIn(
                      index: 5,
                      child: _Section(
                        title: text.appearanceSectionTitle,
                        lead: text.appearanceSectionLead,
                        gap: 14,
                        child: const ThemeRow(),
                      ),
                    ),
                    const SizedBox(height: 26),
                    RiseIn(
                      index: 6,
                      child: Container(
                        height: 1,
                        width: double.infinity,
                        color: colors.divider,
                      ),
                    ),
                    const SizedBox(height: 32),
                    RiseIn(
                      index: 7,
                      child: _Section(
                        title: text.languageSectionTitle,
                        lead: text.languageSectionLead,
                        gap: 14,
                        child: _WriteLock(
                          locked: rewriting,
                          child: const LanguageRow(),
                        ),
                      ),
                    ),
                    const SizedBox(height: 26),
                    RiseIn(
                      index: 8,
                      child: Container(
                        height: 1,
                        width: double.infinity,
                        color: colors.divider,
                      ),
                    ),
                    const SizedBox(height: 26),
                    const RiseIn(index: 9, child: LogoutRow()),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
      bottomNavigationBar: const BottomNav(current: NavTab.profile),
    );
  }
}

/// Holds a profile-writing control inert while a rewrite lands or a save is in
/// flight, so no write races it.
class _WriteLock extends StatelessWidget {
  const _WriteLock({required this.locked, required this.child});

  final bool locked;
  final Widget child;

  @override
  Widget build(BuildContext context) {
    return IgnorePointer(
      ignoring: locked,
      child: Opacity(opacity: locked ? 0.35 : 1, child: child),
    );
  }
}

class _Section extends StatelessWidget {
  const _Section({
    required this.title,
    required this.lead,
    required this.gap,
    required this.child,
  });

  final String title;
  final String lead;
  final double gap;
  final Widget child;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          title,
          style: SonoraText.sectionHeadline.copyWith(color: colors.ink),
        ),
        const SizedBox(height: 4),
        Text(
          lead,
          style: SonoraText.body.copyWith(fontSize: 16, color: colors.text2),
        ),
        SizedBox(height: gap),
        child,
      ],
    );
  }
}
