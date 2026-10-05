import 'package:flutter/material.dart';

import '../l10n/generated/app_localizations.dart';
import '../widgets/progress/rewrite_toast.dart';
import 'theme/theme_data.dart';

class SonoraApp extends StatelessWidget {
  const SonoraApp({
    required this.router,
    required this.themeMode,
    this.locale = const Locale('en'),
    super.key,
  });

  final RouterConfig<Object> router;
  final ThemeMode themeMode;
  final Locale locale;

  @override
  Widget build(BuildContext context) {
    return MaterialApp.router(
      title: 'sonora',
      debugShowCheckedModeBanner: false,
      routerConfig: router,
      theme: sonoraTheme(Brightness.light),
      darkTheme: sonoraTheme(Brightness.dark),
      themeMode: themeMode,
      locale: locale,
      localizationsDelegates: AppText.localizationsDelegates,
      supportedLocales: AppText.supportedLocales,
      builder: (context, child) => Stack(
        fit: StackFit.expand,
        children: [
          GestureDetector(
            behavior: HitTestBehavior.translucent,
            onTap: () => FocusManager.instance.primaryFocus?.unfocus(),
            child: child,
          ),
          // Above the Navigator, so it stays put across tabs and pushed pages.
          const RewriteToast(),
        ],
      ),
    );
  }
}
