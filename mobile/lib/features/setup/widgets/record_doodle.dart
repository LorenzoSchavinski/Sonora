import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../widgets/icons/icons.dart';
import 'drifting_notes.dart';
import 'record_art.dart';

/// The setup artwork: static, sitting on a soft shadow, with notes drifting off.
class RecordDoodle extends StatelessWidget {
  const RecordDoodle({super.key});

  static const double _width = 110;
  static const double _height = 118;

  /// How far the art rides above the row it is laid out in.
  static const double _bleed = 54;

  static const List<DriftNote> _notes = [
    DriftNote(
      glyph: SonoraGlyph.noteSingle,
      x: 0,
      drift: -10,
      size: 12,
      phase: 0,
    ),
    DriftNote(glyph: SonoraGlyph.note, x: 14, drift: 8, size: 9, phase: 1.1),
    DriftNote(
      glyph: SonoraGlyph.noteSingle,
      x: -8,
      drift: -4,
      size: 8,
      phase: 2.1,
    ),
  ];

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: _width,
      height: _height - _bleed,
      child: OverflowBox(
        maxHeight: _height,
        alignment: Alignment.bottomCenter,
        child: SizedBox(
          width: _width,
          height: _height,
          child: Stack(
            clipBehavior: Clip.none,
            children: [
              Positioned(
                left: _width * 0.22,
                right: _width * 0.04,
                bottom: 4,
                height: 12,
                child: DecoratedBox(
                  decoration: BoxDecoration(
                    color: context.colors.moss.withValues(alpha: 0.16),
                    borderRadius: const BorderRadius.all(
                      Radius.elliptical(_width, 6),
                    ),
                  ),
                ),
              ),
              const Positioned.fill(child: RecordArt(width: _width)),
              const Positioned.fill(
                child: DriftingNotes(
                  origin: Offset(_width * 0.6, _height * 0.34),
                  notes: _notes,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
