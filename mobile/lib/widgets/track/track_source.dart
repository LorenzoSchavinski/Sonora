import '../icons/icons.dart';

/// The catalog's glyph; a source this build does not know gets the plain note.
SonoraGlyph sourceGlyph(String source) => switch (source) {
  'spotify' => SonoraGlyph.spotify,
  'itunes' => SonoraGlyph.apple,
  'deezer' => SonoraGlyph.deezer,
  'youtube' => SonoraGlyph.youtube,
  _ => SonoraGlyph.note,
};

/// The catalog's display name; every other source, known or not, reads as sent.
String sourceName(String source) => switch (source) {
  'itunes' => 'apple music',
  _ => source,
};
