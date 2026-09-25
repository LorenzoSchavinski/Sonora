import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../l10n/generated/app_localizations.dart';
import '../../../state/settings_controller.dart';
import '../../../widgets/icons/icons.dart';
import 'option_picker.dart';
import 'settings_row.dart';

const _options = [ThemeMode.light, ThemeMode.dark];

/// A stored `system` reads as whatever the phone is showing right now.
ThemeMode _resolve(BuildContext context, ThemeMode mode) {
  if (mode != ThemeMode.system) return mode;
  return MediaQuery.platformBrightnessOf(context) == Brightness.dark
      ? ThemeMode.dark
      : ThemeMode.light;
}

String _label(AppText text, ThemeMode mode) =>
    mode == ThemeMode.dark ? text.themeDark : text.themeLight;

String _description(AppText text, ThemeMode mode) => mode == ThemeMode.dark
    ? text.themeDarkDescription
    : text.themeLightDescription;

/// Settings row opening the theme picker sheet.
class ThemeRow extends ConsumerWidget {
  const ThemeRow({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final text = AppText.of(context);
    final mode = _resolve(context, ref.watch(settingsProvider).themeMode);
    return SettingsRow(
      glyph: SonoraGlyph.moon,
      label: text.themeLabel,
      value: _label(text, mode),
      onTap: () => showOptionPicker<ThemeMode>(
        context,
        title: text.themeLabel,
        lead: text.themeSheetLead,
        options: _options,
        name: (option) => _label(text, option),
        description: (option) => _description(text, option),
        watchSelected: (context, ref) =>
            _resolve(context, ref.watch(settingsProvider).themeMode),
        onPicked: (ref, option) =>
            ref.read(settingsProvider.notifier).setThemeMode(option),
      ),
    );
  }
}
