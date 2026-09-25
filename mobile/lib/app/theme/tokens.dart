import 'dart:math' as math;

import 'package:flutter/material.dart';

/// The app palette, one fixed set per brightness.
class SonoraColors extends ThemeExtension<SonoraColors> {
  const SonoraColors._({
    required this.canvas,
    required this.ink,
    required this.prose,
    required this.moss,
    required this.record,
    required this.discGroove,
    required this.surfaceUser,
    required this.surfaceAssistant,
    required this.surfaceCard,
    required this.surfaceInput,
    required this.surfacePanel,
    required this.surfaceTile,
    required this.text2,
    required this.text3,
    required this.textStrong,
    required this.placeholder,
    required this.divider,
    required this.controlBorder,
    required this.error,
    required this.onMoss,
    required this.vinylBg,
    required this.apple,
    required this.navShadow,
  });

  const SonoraColors.light()
    : canvas = const Color(0xFFFCFAF3),
      ink = const Color(0xFF080C11),
      prose = const Color(0xFF2F3854),
      moss = const Color(0xFF3D4B39),
      record = const Color(0xFF434F3D),
      discGroove = const Color(0xFF384432),
      surfaceUser = const Color(0xFFE6E7DF),
      surfaceAssistant = const Color(0xFFEAE9E2),
      surfaceCard = const Color(0xFFFBFAF5),
      surfaceInput = const Color(0xFFFDFCF8),
      surfacePanel = const Color(0xFFEDECE5),
      surfaceTile = const Color(0xFFECEBE4),
      text2 = const Color(0xFF657080),
      text3 = const Color(0xFF7F8A91),
      textStrong = const Color(0xFF3A4250),
      placeholder = const Color(0xFF8B939C),
      divider = const Color(0xFFDADBD5),
      controlBorder = const Color(0xFFA5ABA5),
      error = const Color(0xFF98443C),
      onMoss = const Color(0xFFF6F4EA),
      vinylBg = const Color(0xFF1C221B),
      apple = const Color(0xFFFA2D48),
      navShadow = const BoxShadow(
        color: Color(0x14080C11),
        blurRadius: 10,
        offset: Offset(0, 3),
      );

  const SonoraColors.dark()
    : canvas = const Color(0xFF141613),
      ink = const Color(0xFFF1EEE4),
      prose = const Color(0xFFD9DAE4),
      moss = const Color(0xFF5E7556),
      record = const Color(0xFF6B855F),
      discGroove = const Color(0xFF4D6247),
      surfaceUser = const Color(0xFF2A2E29),
      surfaceAssistant = const Color(0xFF232622),
      surfaceCard = const Color(0xFF1B1E1B),
      surfaceInput = const Color(0xFF1A1D1A),
      surfacePanel = const Color(0xFF212420),
      surfaceTile = const Color(0xFF242824),
      text2 = const Color(0xFFA5ADB6),
      text3 = const Color(0xFF7E868E),
      textStrong = const Color(0xFFC9CDD4),
      placeholder = const Color(0xFF6E767E),
      divider = const Color(0xFF2C302B),
      controlBorder = const Color(0xFF4A524A),
      error = const Color(0xFFD07B72),
      onMoss = const Color(0xFFF6F4EA),
      vinylBg = const Color(0xFF0F110F),
      apple = const Color(0xFFFA2D48),
      navShadow = const BoxShadow(
        color: Color(0x66000000),
        blurRadius: 12,
        offset: Offset(0, 3),
      );

  final Color canvas;
  final Color ink;
  final Color prose;
  final Color moss;
  final Color record;
  final Color discGroove;
  final Color surfaceUser;
  final Color surfaceAssistant;
  final Color surfaceCard;
  final Color surfaceInput;
  final Color surfacePanel;
  final Color surfaceTile;
  final Color text2;
  final Color text3;
  final Color textStrong;
  final Color placeholder;
  final Color divider;
  final Color controlBorder;
  final Color error;
  final Color onMoss;
  final Color vinylBg;
  final Color apple;
  final BoxShadow navShadow;

  /// The palette is fixed per brightness, so single tokens are never overridden.
  @override
  SonoraColors copyWith() => this;

  @override
  SonoraColors lerp(ThemeExtension<SonoraColors>? other, double t) {
    if (other is! SonoraColors) return this;
    return SonoraColors._(
      canvas: Color.lerp(canvas, other.canvas, t)!,
      ink: Color.lerp(ink, other.ink, t)!,
      prose: Color.lerp(prose, other.prose, t)!,
      moss: Color.lerp(moss, other.moss, t)!,
      record: Color.lerp(record, other.record, t)!,
      discGroove: Color.lerp(discGroove, other.discGroove, t)!,
      surfaceUser: Color.lerp(surfaceUser, other.surfaceUser, t)!,
      surfaceAssistant: Color.lerp(
        surfaceAssistant,
        other.surfaceAssistant,
        t,
      )!,
      surfaceCard: Color.lerp(surfaceCard, other.surfaceCard, t)!,
      surfaceInput: Color.lerp(surfaceInput, other.surfaceInput, t)!,
      surfacePanel: Color.lerp(surfacePanel, other.surfacePanel, t)!,
      surfaceTile: Color.lerp(surfaceTile, other.surfaceTile, t)!,
      text2: Color.lerp(text2, other.text2, t)!,
      text3: Color.lerp(text3, other.text3, t)!,
      textStrong: Color.lerp(textStrong, other.textStrong, t)!,
      placeholder: Color.lerp(placeholder, other.placeholder, t)!,
      divider: Color.lerp(divider, other.divider, t)!,
      controlBorder: Color.lerp(controlBorder, other.controlBorder, t)!,
      error: Color.lerp(error, other.error, t)!,
      onMoss: Color.lerp(onMoss, other.onMoss, t)!,
      vinylBg: Color.lerp(vinylBg, other.vinylBg, t)!,
      apple: Color.lerp(apple, other.apple, t)!,
      navShadow: BoxShadow.lerp(navShadow, other.navShadow, t)!,
    );
  }
}

abstract final class SonoraRadii {
  static const double card = 18;
  static const double art = 10;
  static const double bubble = 18;
  static const double bubbleTail = 8;
  static const double panel = 20;
  static const double tile = 14;
  static const double pill = 999;
}

abstract final class SonoraSpacing {
  static const double gutter = 22;
  static const double screenBottom = 24;

  /// Below the status bar, gutter sides; top/bottom grow with the device's real safe-area insets.
  static EdgeInsets screenPadding(BuildContext context) {
    final padding = MediaQuery.paddingOf(context);
    return EdgeInsets.fromLTRB(
      gutter,
      padding.top + 12,
      gutter,
      math.max(screenBottom, padding.bottom + 8),
    );
  }

  /// Same as [screenPadding] but bottomless: [BottomNav] reserves its own safe-area gap.
  static EdgeInsets screenPaddingWithNav(BuildContext context) =>
      screenPadding(context).copyWith(bottom: 0);

  static const double s8 = 8;
  static const double s12 = 12;
  static const double s16 = 16;
  static const double s24 = 24;
}

abstract final class SonoraCurves {
  static const Cubic easeOut = Cubic(0.22, 1, 0.36, 1);
  static const Cubic spring = Cubic(0.34, 1.56, 0.64, 1);
}

extension SonoraTheme on BuildContext {
  SonoraColors get colors => Theme.of(this).extension<SonoraColors>()!;
}
