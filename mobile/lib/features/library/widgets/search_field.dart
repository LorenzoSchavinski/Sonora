import 'package:flutter/material.dart';

import '../../../api/models/library.dart';
import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/icons/icons.dart';

/// The library search, ending in the filter button that stands in for the
/// pill row once it collapses.
class SearchField extends StatelessWidget {
  const SearchField({
    required this.controller,
    required this.focus,
    required this.onChanged,
    required this.onClear,
    required this.filter,
    required this.buttonOpacity,
    required this.onFilter,
    super.key,
  });

  static const double height = 48;

  final TextEditingController controller;
  final FocusNode focus;
  final ValueChanged<String> onChanged;
  final VoidCallback onClear;
  final LibraryFilter filter;

  /// The button keeps its slot at any opacity, so the field never resizes.
  final double buttonOpacity;

  /// Null until the pill row has fully collapsed.
  final VoidCallback? onFilter;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    final active = filter != LibraryFilter.all;
    return Container(
      height: height,
      padding: const EdgeInsets.only(left: 20, right: 6),
      decoration: BoxDecoration(
        color: colors.surfaceInput,
        borderRadius: BorderRadius.circular(SonoraRadii.pill),
        border: Border.all(color: colors.controlBorder),
      ),
      child: ValueListenableBuilder<TextEditingValue>(
        valueListenable: controller,
        builder: (context, value, filterButton) => Row(
          spacing: 8,
          children: [
            Expanded(
              child: TextField(
                controller: controller,
                focusNode: focus,
                onChanged: onChanged,
                textInputAction: TextInputAction.search,
                cursorColor: colors.moss,
                style: SonoraText.body.copyWith(color: colors.ink),
                decoration: InputDecoration(
                  isCollapsed: true,
                  border: InputBorder.none,
                  hintText: text.librarySearchPlaceholder,
                  hintStyle: SonoraText.body.copyWith(
                    color: colors.placeholder,
                  ),
                ),
              ),
            ),
            if (value.text.isNotEmpty)
              Semantics(
                button: true,
                label: text.librarySearchClearLabel,
                child: GestureDetector(
                  behavior: HitTestBehavior.opaque,
                  onTap: () {
                    controller.clear();
                    onClear();
                  },
                  child: SizedBox.square(
                    dimension: 36,
                    child: Center(
                      child: SonoraIcon(
                        SonoraGlyph.close,
                        size: 16,
                        color: colors.moss,
                      ),
                    ),
                  ),
                ),
              ),
            filterButton!,
          ],
        ),
        child: IgnorePointer(
          ignoring: onFilter == null,
          child: Opacity(
            opacity: buttonOpacity,
            child: GestureDetector(
              onTap: onFilter,
              child: Container(
                width: 36,
                height: 36,
                decoration: BoxDecoration(
                  color: active ? colors.moss : Colors.transparent,
                  shape: BoxShape.circle,
                ),
                child: Center(
                  child: SonoraIcon(
                    SonoraGlyph.filter,
                    size: 18,
                    color: active ? colors.onMoss : colors.moss,
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
