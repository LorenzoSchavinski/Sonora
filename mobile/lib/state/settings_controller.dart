import 'package:flutter/material.dart' show ThemeMode;
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import '../api/api_error.dart';
import 'profile_controller.dart';
import 'shared_preferences_provider.dart';

/// The language sonora speaks in, independent of the device locale.
enum AppLanguage { en, pt }

extension AppLanguageWire on AppLanguage {
  /// The backend's wire code for this language.
  String get wireCode => switch (this) {
    AppLanguage.en => 'en',
    AppLanguage.pt => 'pt-BR',
  };
}

class Settings {
  const Settings({
    this.themeMode = ThemeMode.system,
    this.language = AppLanguage.en,
  });

  final ThemeMode themeMode;
  final AppLanguage language;

  Settings copyWith({ThemeMode? themeMode, AppLanguage? language}) => Settings(
    themeMode: themeMode ?? this.themeMode,
    language: language ?? this.language,
  );
}

const _themeKey = 'theme_mode';
const _languageKey = 'app_language';

/// Matches [values] by name, or null for an unknown or missing name.
T? _enumByName<T extends Enum>(List<T> values, String? name) {
  for (final value in values) {
    if (value.name == name) return value;
  }
  return null;
}

final settingsProvider = NotifierProvider<SettingsController, Settings>(
  SettingsController.new,
);

class SettingsController extends Notifier<Settings> {
  SharedPreferences get _prefs => ref.read(sharedPreferencesProvider);

  @override
  Settings build() {
    final prefs = _prefs;
    return Settings(
      themeMode:
          _enumByName(ThemeMode.values, prefs.getString(_themeKey)) ??
          ThemeMode.system,
      language:
          _enumByName(AppLanguage.values, prefs.getString(_languageKey)) ??
          AppLanguage.en,
    );
  }

  Future<void> setThemeMode(ThemeMode mode) async {
    state = state.copyWith(themeMode: mode);
    await _prefs.setString(_themeKey, mode.name);
  }

  Future<void> setLanguage(AppLanguage language) async {
    final previous = state.language;
    if (previous == language) return;
    // The setting flips before the api answers, as with preferredCatalog.
    state = state.copyWith(language: language);
    await _prefs.setString(_languageKey, language.name);
    try {
      await ref.read(profileProvider.notifier).setLanguage(language.wireCode);
    } on ApiError catch (e) {
      // 404 means no profile yet; the language pref still applies once one exists.
      if (e.status == 404) return;
      state = state.copyWith(language: previous);
      await _prefs.setString(_languageKey, previous.name);
    }
  }
}
