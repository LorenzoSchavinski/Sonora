import 'package:flutter/widgets.dart';

import '../../api/models/profile.dart';

/// The taste lists under edit: one comma separated field per backend list key.
class TasteDraft {
  TasteDraft(TasteFeatures features)
    : fields = {
        for (final list in features.threads.entries)
          list.key: TextEditingController(text: list.value),
      };

  final Map<String, TextEditingController> fields;

  /// [features] with every list replaced by what its field reads.
  TasteFeatures applyTo(TasteFeatures features) => features.copyWithThreads(
    genres: fields['genres']!.text,
    instruments: fields['instruments']!.text,
    artistsCore: fields['artists_core']!.text,
    avoid: fields['avoid']!.text,
  );

  bool changedFrom(TasteFeatures features) =>
      fields.keys.any((list) => listChanged(list, features));

  /// Compared as shown, so an untouched field never counts as a change.
  bool listChanged(String list, TasteFeatures features) =>
      fields[list]!.text.trim() != features.threads[list];

  /// Refills the fields from the lists a version conflict reloaded.
  void reset(TasteFeatures reloaded) {
    final threads = reloaded.threads;
    for (final field in fields.entries) {
      field.value.text = threads[field.key] ?? '';
    }
  }

  void dispose() {
    for (final controller in fields.values) {
      controller.dispose();
    }
  }
}

/// The rejected [terms], joined under the list they were typed in; only
/// genres and instruments are checked against the vocabulary.
Map<String, String> unknownTermsByList(
  List<String>? terms,
  TasteFeatures lists,
) => terms == null
    ? const {}
    : {
        'genres': ?_typedIn(terms, lists.genres),
        'instruments': ?_typedIn(terms, lists.instruments),
      };

String? _typedIn(List<String> terms, List<String> values) {
  final typed = {for (final value in values) value.toLowerCase()};
  final mine = [
    for (final term in terms)
      if (typed.contains(term.toLowerCase())) term,
  ];
  return mine.isEmpty ? null : mine.join(', ');
}
