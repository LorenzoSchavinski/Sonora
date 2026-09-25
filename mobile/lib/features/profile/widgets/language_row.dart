import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../l10n/generated/app_localizations.dart';
import '../../../state/settings_controller.dart';
import '../../../widgets/icons/icons.dart';
import 'option_picker.dart';
import 'settings_row.dart';

const _labels = <AppLanguage, String>{
  AppLanguage.en: 'english',
  AppLanguage.pt: 'português',
};

/// Settings row opening the language picker sheet.
class LanguageRow extends ConsumerWidget {
  const LanguageRow({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final text = AppText.of(context);
    final language = ref.watch(settingsProvider).language;
    return SettingsRow(
      glyph: SonoraGlyph.chat,
      label: text.languageLabel,
      value: _labels[language]!,
      onTap: () => showOptionPicker<AppLanguage>(
        context,
        title: text.languageLabel,
        lead: text.languageSheetLead,
        options: AppLanguage.values,
        name: (option) => _labels[option]!,
        description: (_) => '',
        watchSelected: (_, ref) => ref.watch(settingsProvider).language,
        onPicked: (ref, option) =>
            ref.read(settingsProvider.notifier).setLanguage(option),
      ),
    );
  }
}
