import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import 'svg_path.dart';

enum SonoraGlyph {
  back,
  chevronRight,
  chevronDown,
  arrow,
  plus,
  close,
  play,
  pause,
  eye,
  pencil,
  like,
  dislike,
  chat,
  settings,
  library,
  filter,
  note,
  noteSingle,
  check,
  send,
  spotify,
  apple,
  deezer,
  youtube,
  moon,
}

class SonoraIcon extends StatelessWidget {
  const SonoraIcon(this.glyph, {this.size = 24, this.color, super.key});

  final SonoraGlyph glyph;
  final double size;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    return CustomPaint(
      size: Size.square(size),
      painter: _GlyphPainter(_glyphs[glyph]!, color ?? context.colors.ink),
    );
  }
}

/// A dot in the sprite's 24 unit box, drawn like the `<circle>` elements.
class _Dot {
  const _Dot(this.cx, this.cy, this.r);

  final double cx;
  final double cy;
  final double r;
}

class _Glyph {
  const _Glyph.stroked(this.width, this.paths, {this.circles = const <_Dot>[]});

  const _Glyph.filled(this.paths) : width = null, circles = const <_Dot>[];

  /// Null when the glyph is filled instead of stroked.
  final double? width;
  final List<String> paths;
  final List<_Dot> circles;
}

const Map<SonoraGlyph, _Glyph> _glyphs = <SonoraGlyph, _Glyph>{
  SonoraGlyph.back: _Glyph.stroked(1.8, <String>['M15 5l-7 7 7 7']),
  SonoraGlyph.chevronRight: _Glyph.stroked(1.8, <String>['M9 5l7 7-7 7']),
  SonoraGlyph.chevronDown: _Glyph.stroked(1.8, <String>['M5 9l7 7 7-7']),
  SonoraGlyph.arrow: _Glyph.stroked(1.8, <String>['M4 12h16M13 5l7 7-7 7']),
  SonoraGlyph.plus: _Glyph.stroked(1.6, <String>['M12 5v14M5 12h14']),
  SonoraGlyph.close: _Glyph.stroked(1.8, <String>['M6 6l12 12M18 6L6 18']),
  SonoraGlyph.play: _Glyph.filled(<String>['M6 4l14 8-14 8z']),
  SonoraGlyph.pause: _Glyph.filled(<String>['M6 4h4v16H6zM14 4h4v16h-4z']),
  SonoraGlyph.eye: _Glyph.stroked(
    1.6,
    <String>['M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z'],
    circles: <_Dot>[_Dot(12, 12, 3)],
  ),
  SonoraGlyph.pencil: _Glyph.stroked(1.6, <String>[
    'M4 20l4.5-1L19 8.5a2 2 0 0 0 0-2.8l-.7-.7a2 2 0 0 0-2.8 0L5 15.5z',
    'M13.5 7l3.5 3.5',
  ]),
  SonoraGlyph.like: _Glyph.stroked(1.5, <String>[
    'M7 10v10H4V10zM7 10l4-7c1.5 0 2.5 1 2.5 2.5V9h5a2 2 0 0 1 2 2.3l-1.2 7A2 2 0 0 1 17.3 20H7',
  ]),
  SonoraGlyph.dislike: _Glyph.stroked(1.5, <String>[
    'M17 14V4h3v10zM17 14l-4 7c-1.5 0-2.5-1-2.5-2.5V15h-5a2 2 0 0 1-2-2.3l1.2-7A2 2 0 0 1 6.7 4H17',
  ]),
  SonoraGlyph.chat: _Glyph.stroked(1.6, <String>[
    'M4 6a3 3 0 0 1 3-3h10a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3h-6l-5 4v-4a3 3 0 0 1-2-3z',
  ]),
  SonoraGlyph.settings: _Glyph.stroked(
    1.6,
    <String>['M4 8h9M17 8h3', 'M4 16h3M13 16h7'],
    circles: <_Dot>[_Dot(15, 8, 2.2), _Dot(9, 16, 2.2)],
  ),
  SonoraGlyph.library: _Glyph.stroked(1.6, <String>[
    'M5 4v16M10 4v16M14.5 4.5l4.5 15',
  ]),
  SonoraGlyph.filter: _Glyph.stroked(1.8, <String>['M4 7h16M7 12h10M10 17h4']),
  SonoraGlyph.note: _Glyph.stroked(
    1.6,
    <String>['M9 18V6l11-2v12'],
    circles: <_Dot>[_Dot(6.5, 18, 2.5), _Dot(17.5, 16, 2.5)],
  ),
  SonoraGlyph.noteSingle: _Glyph.filled(<String>[
    'M14 3v11.2a3.5 3.5 0 1 1-2-3.1V3z',
    'M12 3h2c0 3 2 4 4 5.5-1-2.5-2-3-2-5.5z',
  ]),
  SonoraGlyph.check: _Glyph.stroked(3, <String>['M5 12l5 5 9-10']),
  SonoraGlyph.send: _Glyph.stroked(1.8, <String>['M5 12h14M13 6l6 6-6 6']),
  SonoraGlyph.spotify: _Glyph.filled(<String>[
    'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm4.6 14.4a.6.6 0 0 1-.9.2c-2.4-1.5-5.4-1.8-9-1a.6.6 0 1 1-.3-1.2c3.9-.9 7.3-.5 9.9 1.1.3.2.4.6.3.9zm1.2-2.7a.8.8 0 0 1-1.1.2c-2.8-1.7-7-2.2-10.2-1.2a.8.8 0 1 1-.5-1.5c3.7-1.1 8.3-.6 11.5 1.4.4.2.5.7.3 1.1zm.1-2.9C14.6 8.8 9.2 8.6 6 9.6a.9.9 0 1 1-.5-1.8c3.7-1.1 9.7-.9 13.5 1.4a.9.9 0 0 1-.9 1.6z',
  ]),
  SonoraGlyph.apple: _Glyph.filled(<String>[
    'M17 3l-8 1.8v10.4a3 3 0 1 0 1.5 2.6V8.4l5-1.1v6a3 3 0 1 0 1.5 2.6z',
  ]),
  SonoraGlyph.deezer: _Glyph.filled(<String>[
    'M3 15h3.5v3H3zM8 12h3.5v6H8zM13 9h3.5v9H13zM18 5h3.5v13H18z',
  ]),
  SonoraGlyph.youtube: _Glyph.filled(<String>[
    'M22 8.2a2.8 2.8 0 0 0-2-2C18.3 5.8 12 5.8 12 5.8s-6.3 0-8 .4a2.8 2.8 0 0 0-2 2C1.6 9.9 1.6 12 1.6 12s0 2.1.4 3.8a2.8 2.8 0 0 0 2 2c1.7.4 8 .4 8 .4s6.3 0 8-.4a2.8 2.8 0 0 0 2-2c.4-1.7.4-3.8.4-3.8s0-2.1-.4-3.8zM10 15V9l5.2 3z',
  ]),
  SonoraGlyph.moon: _Glyph.stroked(1.8, <String>[
    'M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z',
  ]),
};

/// Parsed once per glyph and reused; a canvas scale replaces per-paint transforms.
final Map<_Glyph, List<Path>> _pathCache = <_Glyph, List<Path>>{};

List<Path> _pathsFor(_Glyph glyph) =>
    _pathCache[glyph] ??= <Path>[for (final d in glyph.paths) parseSvgPath(d)];

class _GlyphPainter extends CustomPainter {
  const _GlyphPainter(this.glyph, this.color);

  final _Glyph glyph;
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final scale = size.width / 24;
    final width = glyph.width;
    final paint = Paint()..color = color;
    if (width != null) {
      paint
        ..style = PaintingStyle.stroke
        ..strokeWidth = width
        ..strokeCap = StrokeCap.round
        ..strokeJoin = StrokeJoin.round;
    }

    canvas.save();
    canvas.scale(scale);
    for (final path in _pathsFor(glyph)) {
      canvas.drawPath(path, paint);
    }
    for (final dot in glyph.circles) {
      canvas.drawCircle(Offset(dot.cx, dot.cy), dot.r, paint);
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(_GlyphPainter oldDelegate) =>
      oldDelegate.glyph != glyph || oldDelegate.color != color;
}
