import 'package:flutter/material.dart';

/// Colourless type roles shared by both palettes; callers apply the colour.
abstract final class SonoraText {
  static const String family = 'DM Sans';

  static const TextStyle wordmark = TextStyle(
    fontFamily: family,
    fontSize: 32,
    height: 1,
    letterSpacing: -1.2,
  );

  static const TextStyle wordmarkSmall = TextStyle(
    fontFamily: family,
    fontSize: 26,
    height: 1,
    letterSpacing: -0.8,
  );

  static const TextStyle welcomeHeadline = TextStyle(
    fontFamily: family,
    fontSize: 46,
    height: 47 / 46,
    letterSpacing: -1.6,
  );

  static const TextStyle pageHeadline = TextStyle(
    fontFamily: family,
    fontSize: 36,
    height: 39 / 36,
    letterSpacing: -1,
  );

  static const TextStyle loginHeadline = TextStyle(
    fontFamily: family,
    fontSize: 42,
    height: 45 / 42,
    letterSpacing: -1.4,
  );

  static const TextStyle sectionHeadline = TextStyle(
    fontFamily: family,
    fontSize: 28,
    height: 32 / 28,
    letterSpacing: -0.6,
  );

  static const TextStyle reviewStatement = TextStyle(
    fontFamily: family,
    fontSize: 23,
    height: 29 / 23,
    letterSpacing: -0.6,
  );

  static const TextStyle summaryStatement = TextStyle(
    fontFamily: family,
    fontSize: 18,
    height: 1.28,
    letterSpacing: -0.5,
  );

  static const TextStyle body = TextStyle(
    fontFamily: family,
    fontSize: 17,
    height: 25 / 17,
  );

  static const TextStyle bubble = TextStyle(
    fontFamily: family,
    fontSize: 18,
    height: 23 / 18,
  );

  static const TextStyle songTitle = TextStyle(
    fontFamily: family,
    fontSize: 18,
    height: 22 / 18,
    letterSpacing: -0.2,
  );

  static const TextStyle artist = TextStyle(
    fontFamily: family,
    fontSize: 15,
    height: 20 / 15,
  );

  static const TextStyle explanation = TextStyle(
    fontFamily: family,
    fontSize: 14,
    height: 20 / 14,
  );

  static const TextStyle button = TextStyle(
    fontFamily: family,
    fontSize: 19,
    height: 22 / 19,
  );

  static const TextStyle nav = TextStyle(
    fontFamily: family,
    fontSize: 18,
    height: 22 / 18,
  );

  static const TextStyle segment = TextStyle(
    fontFamily: family,
    fontSize: 15,
    height: 22 / 15,
  );

  /// Uppercase is the caller's, Dart has no text-transform.
  static const TextStyle tasteLabel = TextStyle(
    fontFamily: family,
    fontSize: 12,
    height: 16 / 12,
    letterSpacing: 2.2,
    fontWeight: FontWeight.w500,
  );

  static const TextStyle tiny = TextStyle(
    fontFamily: family,
    fontSize: 13,
    height: 17 / 13,
  );
}
