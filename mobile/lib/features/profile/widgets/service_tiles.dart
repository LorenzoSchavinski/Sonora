import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../widgets/icons/icons.dart';

const _services = <(String, SonoraGlyph)>[
  ('spotify', SonoraGlyph.spotify),
  ('deezer', SonoraGlyph.deezer),
  ('youtube', SonoraGlyph.youtube),
  ('itunes', SonoraGlyph.note),
];

/// Where recommended tracks open; one catalog at a time.
class ServiceTiles extends StatelessWidget {
  const ServiceTiles({
    required this.selected,
    required this.onSelected,
    super.key,
  });

  final String selected;
  final ValueChanged<String> onSelected;

  @override
  Widget build(BuildContext context) {
    return Row(
      spacing: 10,
      children: [
        for (final (name, glyph) in _services)
          Expanded(
            child: AspectRatio(
              aspectRatio: 1,
              child: _Tile(
                name: name,
                glyph: glyph,
                selected: name == selected,
                onTap: () => onSelected(name),
              ),
            ),
          ),
      ],
    );
  }
}

class _Tile extends StatelessWidget {
  const _Tile({
    required this.name,
    required this.glyph,
    required this.selected,
    required this.onTap,
  });

  final String name;
  final SonoraGlyph glyph;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final content = selected ? colors.onMoss : colors.ink;
    return Semantics(
      button: true,
      selected: selected,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: onTap,
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 250),
          decoration: BoxDecoration(
            color: selected ? colors.moss : colors.surfaceTile,
            borderRadius: BorderRadius.circular(SonoraRadii.tile),
          ),
          child: Stack(
            children: [
              Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  spacing: 10,
                  children: [
                    SonoraIcon(glyph, size: 30, color: content),
                    Text(
                      name,
                      style: SonoraText.segment.copyWith(color: content),
                    ),
                  ],
                ),
              ),
              Positioned(
                top: 6,
                right: 6,
                child: AnimatedScale(
                  scale: selected ? 1 : 0,
                  duration: const Duration(milliseconds: 350),
                  curve: SonoraCurves.spring,
                  child: Container(
                    width: 20,
                    height: 20,
                    decoration: BoxDecoration(
                      color: colors.onMoss,
                      shape: BoxShape.circle,
                    ),
                    child: Center(
                      child: SonoraIcon(
                        SonoraGlyph.check,
                        size: 12,
                        color: colors.moss,
                      ),
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
