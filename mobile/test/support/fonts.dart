import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

/// The test font is wider than DM Sans, so load the real one before pumping.
Future<void> loadDmSans(WidgetTester tester) => tester.runAsync(() async {
  final font = FontLoader('DM Sans')
    ..addFont(rootBundle.load('assets/fonts/DMSans.ttf'));
  await font.load();
});
