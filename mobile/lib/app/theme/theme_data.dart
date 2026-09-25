import 'package:flutter/material.dart';

import 'tokens.dart';
import 'typography.dart';

/// Material carries the palette only as a fallback; widgets read [SonoraColors].
ThemeData sonoraTheme(Brightness brightness) {
  final colors = brightness == Brightness.light
      ? const SonoraColors.light()
      : const SonoraColors.dark();
  return ThemeData(
    useMaterial3: true,
    brightness: brightness,
    fontFamily: SonoraText.family,
    scaffoldBackgroundColor: colors.canvas,
    splashFactory: NoSplash.splashFactory,
    splashColor: Colors.transparent,
    highlightColor: Colors.transparent,
    colorScheme: ColorScheme(
      brightness: brightness,
      primary: colors.moss,
      onPrimary: colors.onMoss,
      secondary: colors.moss,
      onSecondary: colors.onMoss,
      error: colors.error,
      onError: colors.onMoss,
      surface: colors.canvas,
      onSurface: colors.ink,
    ),
    textTheme: TextTheme(
      bodyMedium: SonoraText.body.copyWith(color: colors.ink),
    ),
    extensions: [colors],
  );
}
