import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../icons/icons.dart';

/// The app's top level screens, in pill order.
enum NavTab {
  library(SonoraGlyph.library, '/library'),
  chat(SonoraGlyph.chat, '/chat'),
  profile(SonoraGlyph.settings, '/profile');

  const NavTab(this.glyph, this.route);

  final SonoraGlyph glyph;
  final String route;

  String label(AppText text) => switch (this) {
    NavTab.library => text.navLibraryLabel,
    NavTab.chat => text.navChatLabel,
    NavTab.profile => text.navSettingsLabel,
  };
}

const double _inset = 6;
const double _height = 54;

/// Floating outlined pill of the top level tabs: the current one spelled out,
/// the others icon only. Built for [Scaffold.bottomNavigationBar], which the keyboard covers.
class BottomNav extends StatelessWidget {
  const BottomNav({required this.current, super.key});

  final NavTab current;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    // Below the safe area, transparent and still tappable, so taps near the edge register.
    final belowSafeArea = math.max(8.0, MediaQuery.paddingOf(context).bottom);
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: SonoraSpacing.gutter),
      child: Stack(
        children: [
          Positioned(
            left: 0,
            right: 0,
            top: 0,
            height: _height + 2 * _inset,
            child: DecoratedBox(
              decoration: BoxDecoration(
                color: colors.surfaceInput,
                border: Border.all(color: colors.controlBorder),
                borderRadius: BorderRadius.circular(SonoraRadii.pill),
                boxShadow: [colors.navShadow],
              ),
            ),
          ),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: _inset),
            child: Row(
              children: [
                for (final tab in NavTab.values)
                  if (tab == current)
                    _Tab(tab: tab, selected: true, belowSafeArea: belowSafeArea)
                  else
                    Expanded(
                      child: _Tab(
                        tab: tab,
                        selected: false,
                        belowSafeArea: belowSafeArea,
                      ),
                    ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _Tab extends StatelessWidget {
  const _Tab({
    required this.tab,
    required this.selected,
    required this.belowSafeArea,
  });

  final NavTab tab;
  final bool selected;
  final double belowSafeArea;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final label = tab.label(AppText.of(context));
    return Semantics(
      button: true,
      selected: selected,
      label: label,
      excludeSemantics: true,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: () {
          if (!selected) context.go(tab.route);
        },
        child: Padding(
          padding: EdgeInsets.only(top: _inset, bottom: _inset + belowSafeArea),
          child: Container(
            height: _height,
            padding: const EdgeInsets.symmetric(horizontal: 18),
            decoration: selected
                ? BoxDecoration(
                    color: colors.surfaceUser,
                    borderRadius: BorderRadius.circular(SonoraRadii.pill),
                  )
                : null,
            child: Row(
              mainAxisSize: MainAxisSize.min,
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                SonoraIcon(
                  tab.glyph,
                  size: 24,
                  color: selected ? colors.moss : colors.text2,
                ),
                if (selected)
                  // Each tab's screen mounts its own nav, so the label grows in on mount.
                  TweenAnimationBuilder<double>(
                    tween: Tween<double>(begin: 0, end: 1),
                    duration: const Duration(milliseconds: 250),
                    curve: SonoraCurves.easeOut,
                    builder: (context, t, child) => ClipRect(
                      child: Align(
                        alignment: Alignment.centerLeft,
                        widthFactor: t,
                        child: Opacity(opacity: t, child: child),
                      ),
                    ),
                    child: Padding(
                      padding: const EdgeInsets.only(left: 10),
                      child: Text(
                        label,
                        maxLines: 1,
                        style: SonoraText.nav.copyWith(color: colors.ink),
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
