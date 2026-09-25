import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../widgets/icons/icons.dart';

/// One note in the loop: where it starts, how far it slides, and its phase.
class DriftNote {
  const DriftNote({
    required this.glyph,
    required this.x,
    required this.drift,
    required this.size,
    required this.phase,
  });

  final SonoraGlyph glyph;
  final double x;
  final double drift;
  final double size;

  /// Seconds into the shared loop at which this note starts.
  final double phase;
}

/// Notes rising off the artwork like dust, looping forever.
class DriftingNotes extends StatefulWidget {
  const DriftingNotes({required this.origin, required this.notes, super.key});

  static const double loopSeconds = 3.2;

  final Offset origin;
  final List<DriftNote> notes;

  @override
  State<DriftingNotes> createState() => _DriftingNotesState();
}

class _DriftingNotesState extends State<DriftingNotes>
    with SingleTickerProviderStateMixin {
  late final AnimationController _controller;

  @override
  void initState() {
    super.initState();
    _controller = AnimationController(
      vsync: this,
      duration: Duration(
        milliseconds: (DriftingNotes.loopSeconds * 1000).round(),
      ),
    );
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!MediaQuery.disableAnimationsOf(context) && !_controller.isAnimating) {
      _controller.repeat();
    }
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    // At rest the notes are transparent, so still frames show nothing at all.
    if (MediaQuery.disableAnimationsOf(context)) return const SizedBox.shrink();
    final moss = context.colors.moss;
    return RepaintBoundary(
      child: AnimatedBuilder(
        animation: _controller,
        builder: (context, _) => Stack(
          clipBehavior: Clip.none,
          children: [for (final note in widget.notes) _note(note, moss)],
        ),
      ),
    );
  }

  Widget _note(DriftNote note, Color color) {
    final p = (_controller.value - note.phase / DriftingNotes.loopSeconds) % 1;
    final t = SonoraCurves.easeOut.transform(p);
    final opacity = p < 0.2 ? p / 0.2 * 0.9 : (1 - (p - 0.2) / 0.8) * 0.9;
    return Positioned(
      left: widget.origin.dx + note.x + note.drift * t,
      top: widget.origin.dy + 6 - 52 * t,
      child: Opacity(
        opacity: opacity,
        child: Transform.rotate(
          angle: (-6 + 16 * t) * math.pi / 180,
          child: Transform.scale(
            scale: 0.7 + 0.3 * t,
            child: SonoraIcon(note.glyph, size: note.size, color: color),
          ),
        ),
      ),
    );
  }
}
