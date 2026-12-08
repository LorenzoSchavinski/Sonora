import 'package:flutter/material.dart';

import '../../l10n/generated/app_localizations.dart';
import '../fields/growing_field.dart';
import '../fields/term_length_formatter.dart';
import 'taste_field_labels.dart';

/// One labelled field per taste list, keyed by its backend list key.
class TasteListFields extends StatelessWidget {
  const TasteListFields({
    required this.fields,
    this.unknownTerms = const {},
    super.key,
  });

  final Map<String, TextEditingController> fields;

  /// Rejected terms per list key, when a save was refused.
  final Map<String, String> unknownTerms;

  @override
  Widget build(BuildContext context) {
    final text = AppText.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        for (final MapEntry(key: list, value: controller) in fields.entries)
          Padding(
            padding: const EdgeInsets.only(bottom: 14),
            child: GrowingField(
              label: tasteFieldLabel(text, list),
              controller: controller,
              inputFormatters: const [TermLengthFormatter()],
              error: switch (unknownTerms[list]) {
                final terms? => text.editorUnknownTerms(terms),
                null => null,
              },
            ),
          ),
      ],
    );
  }
}
