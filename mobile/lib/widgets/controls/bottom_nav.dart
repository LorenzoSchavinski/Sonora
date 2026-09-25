import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../icons/icons.dart';
import 'sliding_pill.dart';

/// The app's top level screens, in pill order.
enum NavTab {
  chat(SonoraGlyph.chat, '/chat'),
  profile(SonoraGlyph.settings, '/profile');

  const NavTab(this.glyph, this.route);

  final SonoraGlyph glyph;
  final String route;

  String label(AppText text) => switch (this) {
    NavTab.chat => text.navChatLabel,
    NavTab.profile => text.navSettingsLabel,
  };
}

/// Floating outlined pill switching between chat and profile.
class BottomNav extends StatelessWidget {
  const BottomNav({required this.current, super.key});

  final NavTab current;

  void _select(BuildContext context, NavTab tab) {
    if (tab != current) context.go(tab.route);
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    // Below the safe area, transparent and still tappable, so taps near the edge register.
    final belowSafeArea = math.max(8.0, MediaQuery.paddingOf(context).bottom);
    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        SlidingPill(
          count: NavTab.values.length,
          index: current.index,
          onChanged: (i) => _select(context, NavTab.values[i]),
          inset: 6,
          height: 54,
          slide: const Duration(milliseconds: 400),
          shadows: [colors.navShadow],
          segmentBuilder: (context, i) => TweenAnimationBuilder<double>(
            tween: Tween<double>(end: i == current.index ? 1 : 0),
            duration: const Duration(milliseconds: 250),
            builder: (context, t, _) => Row(
              mainAxisAlignment: MainAxisAlignment.center,
              spacing: 12,
              children: [
                SonoraIcon(
                  NavTab.values[i].glyph,
                  size: 24,
                  color: Color.lerp(colors.text2, colors.moss, t)!,
                ),
                Text(
                  NavTab.values[i].label(text),
                  style: SonoraText.nav.copyWith(
                    color: Color.lerp(colors.text2, colors.ink, t)!,
                  ),
                ),
              ],
            ),
          ),
        ),
        Row(
          children: [
            for (final tab in NavTab.values)
              Expanded(
                child: GestureDetector(
                  behavior: HitTestBehavior.opaque,
                  onTap: () => _select(context, tab),
                  child: SizedBox(height: belowSafeArea),
                ),
              ),
          ],
        ),
      ],
    );
  }
}
