import 'package:flutter/material.dart';

import '../../../widgets/icons/icons.dart';
import 'drifting_notes.dart';
import 'record_art.dart';

/// The generating artwork: the record floats in place while notes drift off it.
class FloatingRecord extends StatefulWidget {
  const FloatingRecord({super.key});

  static const double _width = 140;
  static const double _height = 150;

  static const List<DriftNote> _notes = [
    DriftNote(
      glyph: SonoraGlyph.noteSingle,
      x: 0,
      drift: -10,
      size: 14,
      phase: 0,
    ),
    DriftNote(glyph: SonoraGlyph.note, x: 18, drift: 8, size: 11, phase: 1.1),
    DriftNote(
      glyph: SonoraGlyph.noteSingle,
      x: -10,
      drift: -4,
      size: 10,
      phase: 2.1,
    ),
  ];

  @override
  State<FloatingRecord> createState() => _FloatingRecordState();
}

class _FloatingRecordState extends State<FloatingRecord>
    with SingleTickerProviderStateMixin {
  late final AnimationController _float;

  @override
  void initState() {
    super.initState();
    _float = AnimationController(
      vsync: this,
      duration: const Duration(seconds: 2),
    );
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!MediaQuery.disableAnimationsOf(context) && !_float.isAnimating) {
      _float.repeat(reverse: true);
    }
  }

  @override
  void dispose() {
    _float.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    const art = RecordArt(width: FloatingRecord._width);
    return SizedBox(
      width: FloatingRecord._width,
      height: FloatingRecord._height,
      child: Stack(
        clipBehavior: Clip.none,
        children: [
          Positioned.fill(
            child: MediaQuery.disableAnimationsOf(context)
                ? art
                : RepaintBoundary(
                    child: AnimatedBuilder(
                      animation: _float,
                      builder: (context, child) => Transform.translate(
                        offset: Offset(
                          0,
                          -7 * Curves.easeInOut.transform(_float.value),
                        ),
                        child: child,
                      ),
                      child: art,
                    ),
                  ),
          ),
          const Positioned.fill(
            child: DriftingNotes(
              origin: Offset(
                FloatingRecord._width * 0.62,
                FloatingRecord._height * 0.3,
              ),
              notes: FloatingRecord._notes,
            ),
          ),
        ],
      ),
    );
  }
}
