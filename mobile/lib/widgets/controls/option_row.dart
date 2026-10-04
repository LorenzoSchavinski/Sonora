import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';

/// Radio row for sheet pickers.
class OptionRow extends StatelessWidget {
  const OptionRow({
    required this.name,
    required this.description,
    required this.selected,
    required this.onTap,
    this.showDivider = true,
    super.key,
  });

  final String name;
  final String description;
  final bool selected;
  final VoidCallback onTap;
  final bool showDivider;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Semantics(
      button: true,
      selected: selected,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.symmetric(vertical: 14),
          decoration: showDivider
              ? BoxDecoration(
                  border: Border(bottom: BorderSide(color: colors.divider)),
                )
              : null,
          child: Row(
            spacing: 12,
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  spacing: 2,
                  children: [
                    Text(
                      name,
                      style: SonoraText.body.copyWith(color: colors.ink),
                    ),
                    Text(
                      description,
                      style: SonoraText.explanation.copyWith(
                        color: colors.text2,
                      ),
                    ),
                  ],
                ),
              ),
              _Radio(selected: selected),
            ],
          ),
        ),
      ),
    );
  }
}

class _Radio extends StatelessWidget {
  const _Radio({required this.selected});

  final bool selected;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return AnimatedContainer(
      duration: const Duration(milliseconds: 200),
      width: 22,
      height: 22,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        color: selected ? colors.moss : Colors.transparent,
        border: Border.all(
          color: selected ? colors.moss : colors.controlBorder,
        ),
      ),
      child: Center(
        child: AnimatedScale(
          scale: selected ? 1 : 0,
          duration: const Duration(milliseconds: 250),
          curve: SonoraCurves.spring,
          child: Container(
            width: 10,
            height: 10,
            decoration: BoxDecoration(
              color: colors.onMoss,
              shape: BoxShape.circle,
            ),
          ),
        ),
      ),
    );
  }
}
