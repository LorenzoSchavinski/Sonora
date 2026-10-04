import 'dart:ui';

const Map<String, int> _arity = <String, int>{
  'M': 2,
  'L': 2,
  'H': 1,
  'V': 1,
  'C': 6,
  'S': 4,
  'A': 7,
  'Z': 0,
};

final RegExp _token = RegExp(r'([MmLlHhVvCcSsAaZz])|(-?\d*\.?\d+)');

/// Path-data parser for the icon sprite: M L H V C S A Z, absolute and relative.
Path parseSvgPath(String data) {
  final path = Path();
  final args = <double>[];
  var command = '';
  var cursor = Offset.zero;
  var subpathStart = Offset.zero;
  var lastControl = Offset.zero;

  void run() {
    final relative = command == command.toLowerCase();
    Offset at(int i) => relative
        ? cursor + Offset(args[i], args[i + 1])
        : Offset(args[i], args[i + 1]);
    switch (command.toUpperCase()) {
      case 'M':
        cursor = at(0);
        subpathStart = cursor;
        lastControl = cursor;
        path.moveTo(cursor.dx, cursor.dy);
        command = relative ? 'l' : 'L';
      case 'L':
        cursor = at(0);
        lastControl = cursor;
        path.lineTo(cursor.dx, cursor.dy);
      case 'H':
        cursor = Offset(relative ? cursor.dx + args[0] : args[0], cursor.dy);
        lastControl = cursor;
        path.lineTo(cursor.dx, cursor.dy);
      case 'V':
        cursor = Offset(cursor.dx, relative ? cursor.dy + args[0] : args[0]);
        lastControl = cursor;
        path.lineTo(cursor.dx, cursor.dy);
      case 'C':
        final first = at(0);
        final second = at(2);
        cursor = at(4);
        path.cubicTo(
          first.dx,
          first.dy,
          second.dx,
          second.dy,
          cursor.dx,
          cursor.dy,
        );
        lastControl = second;
      case 'S':
        final first = cursor * 2 - lastControl;
        final second = at(0);
        cursor = at(2);
        path.cubicTo(
          first.dx,
          first.dy,
          second.dx,
          second.dy,
          cursor.dx,
          cursor.dy,
        );
        lastControl = second;
      case 'A':
        cursor = relative
            ? cursor + Offset(args[5], args[6])
            : Offset(args[5], args[6]);
        path.arcToPoint(
          cursor,
          radius: Radius.elliptical(args[0], args[1]),
          rotation: args[2],
          largeArc: args[3] != 0,
          clockwise: args[4] != 0,
        );
        lastControl = cursor;
      case 'Z':
        path.close();
        cursor = subpathStart;
        lastControl = cursor;
    }
    args.clear();
  }

  for (final match in _token.allMatches(data)) {
    final letter = match.group(1);
    if (letter != null) {
      command = letter;
      if (letter.toUpperCase() == 'Z') run();
      continue;
    }
    args.add(double.parse(match.group(2)!));
    if (args.length == _arity[command.toUpperCase()]) run();
  }
  return path;
}
