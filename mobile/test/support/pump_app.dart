import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/app/theme/theme_data.dart';
import 'package:sonora/l10n/generated/app_localizations.dart';

/// The app shell every widget test needs: theme, localizations, no router.
Widget sonoraTestApp(Widget child, {Locale? locale}) => MaterialApp(
  debugShowCheckedModeBanner: false,
  theme: sonoraTheme(Brightness.light),
  locale: locale,
  localizationsDelegates: AppText.localizationsDelegates,
  supportedLocales: AppText.supportedLocales,
  home: child,
);

/// The same shell for tests that drive a router instead of a single screen.
Widget sonoraTestRouterApp(RouterConfig<Object> router) => MaterialApp.router(
  debugShowCheckedModeBanner: false,
  theme: sonoraTheme(Brightness.light),
  routerConfig: router,
  localizationsDelegates: AppText.localizationsDelegates,
  supportedLocales: AppText.supportedLocales,
);

/// Pumps [child] inside [sonoraTestApp], optionally under a riverpod [container].
Future<void> pumpApp(
  WidgetTester tester,
  Widget child, {
  ProviderContainer? container,
}) {
  final app = sonoraTestApp(child);
  return tester.pumpWidget(
    container == null
        ? app
        : UncontrolledProviderScope(container: container, child: app),
  );
}
