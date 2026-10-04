import '../../l10n/generated/app_localizations.dart';

/// Localized label for a taste_features list, keyed like the backend's lists.
String tasteFieldLabel(AppText text, String list) => switch (list) {
  'genres' => text.tasteFieldGenres,
  'instruments' => text.tasteFieldInstruments,
  'artists_core' => text.tasteFieldArtistsCore,
  'avoid' => text.tasteFieldAvoid,
  _ => list,
};
