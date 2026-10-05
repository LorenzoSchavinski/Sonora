import 'package:flutter/material.dart';

import '../../../api/models/library.dart';
import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/icons/icons.dart';
import '../../../widgets/menu/dropdown_panel.dart';
import 'filter_labels.dart';

/// The filter picker the collapsed header opens, a check on the current one.
class FilterMenu extends StatelessWidget {
  const FilterMenu({
    required this.selected,
    required this.onSelected,
    super.key,
  });

  final LibraryFilter selected;
  final ValueChanged<LibraryFilter> onSelected;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return DropdownPanel(
      origin: Alignment.topRight,
      rows: [
        for (final filter in LibraryFilter.values)
          GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: () => onSelected(filter),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
              child: Row(
                children: [
                  Expanded(
                    child: Text(
                      filterLabel(text, filter),
                      style: SonoraText.artist.copyWith(color: colors.ink),
                    ),
                  ),
                  if (filter == selected)
                    SonoraIcon(SonoraGlyph.check, size: 18, color: colors.moss),
                ],
              ),
            ),
          ),
      ],
    );
  }
}
