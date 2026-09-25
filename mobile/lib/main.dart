import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app/app.dart';
import 'app/router.dart';
import 'state/settings_controller.dart';
import 'state/shared_preferences_provider.dart';

void main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final prefs = await SharedPreferences.getInstance();
  runApp(
    ProviderScope(
      overrides: [sharedPreferencesProvider.overrideWithValue(prefs)],
      child: const _Sonora(),
    ),
  );
}

/// Watching settings both restores the stored preferences and picks the theme and language.
class _Sonora extends ConsumerWidget {
  const _Sonora();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final settings = ref.watch(settingsProvider);
    return SonoraApp(
      router: ref.watch(routerProvider),
      themeMode: settings.themeMode,
      locale: Locale(settings.language.name),
    );
  }
}
