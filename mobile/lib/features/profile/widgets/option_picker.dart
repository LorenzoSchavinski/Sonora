import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../widgets/controls/option_row.dart';
import '../../../widgets/sheet/sonora_sheet.dart';

/// Radio sheet over [options] that saves a pick and then closes.
Future<void> showOptionPicker<T>(
  BuildContext context, {
  required String title,
  required String lead,
  required List<T> options,
  required String Function(T option) name,
  required String Function(T option) description,
  required T Function(BuildContext context, WidgetRef ref) watchSelected,
  required Future<void> Function(WidgetRef ref, T option) onPicked,
}) {
  return showSonoraSheet<void>(
    context,
    title: title,
    lead: lead,
    body: Consumer(
      builder: (context, ref, _) {
        final selected = watchSelected(context, ref);
        return Column(
          children: [
            for (final option in options)
              OptionRow(
                name: name(option),
                description: description(option),
                selected: option == selected,
                showDivider: option != options.last,
                onTap: () async {
                  final navigator = Navigator.of(context);
                  await onPicked(ref, option);
                  if (context.mounted &&
                      (ModalRoute.of(context)?.isCurrent ?? false)) {
                    navigator.pop();
                  }
                },
              ),
          ],
        );
      },
    ),
  );
}
