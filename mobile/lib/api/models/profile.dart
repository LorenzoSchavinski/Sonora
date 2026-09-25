import 'json_lists.dart';

/// Structured taste lists, edited on the profile detail screen.
class TasteFeatures {
  const TasteFeatures({
    this.genres = const [],
    this.instruments = const [],
    this.artistsCore = const [],
    this.avoid = const [],
  });

  factory TasteFeatures.fromJson(Map<String, dynamic> json) => TasteFeatures(
    genres: stringList(json['genres']),
    instruments: stringList(json['instruments']),
    artistsCore: stringList(json['artists_core']),
    avoid: stringList(json['avoid']),
  );

  final List<String> genres;
  final List<String> instruments;
  final List<String> artistsCore;
  final List<String> avoid;

  TasteFeatures copyWith({
    List<String>? genres,
    List<String>? instruments,
    List<String>? artistsCore,
    List<String>? avoid,
  }) => TasteFeatures(
    genres: genres ?? this.genres,
    instruments: instruments ?? this.instruments,
    artistsCore: artistsCore ?? this.artistsCore,
    avoid: avoid ?? this.avoid,
  );

  /// One comma separated row per list, keyed by its backend list key.
  Map<String, String> get threads => {
    'genres': genres.join(', '),
    'instruments': instruments.join(', '),
    'artists_core': artistsCore.join(', '),
    'avoid': avoid.join(', '),
  };

  /// Inverse of [threads].
  TasteFeatures copyWithThreads({
    required String genres,
    required String instruments,
    required String artistsCore,
    required String avoid,
  }) => copyWith(
    genres: _split(genres),
    instruments: _split(instruments),
    artistsCore: _split(artistsCore),
    avoid: _split(avoid),
  );
}

List<String> _split(String row) => [
  for (final part in row.split(','))
    if (part.trim().isNotEmpty) part.trim(),
];

class Profile {
  const Profile({
    required this.displayText,
    required this.tasteFeatures,
    required this.version,
    required this.preferredCatalog,
  });

  factory Profile.fromJson(Map<String, dynamic> json) => Profile(
    displayText: json['display_text'] as String? ?? '',
    tasteFeatures: TasteFeatures.fromJson(
      json['taste_features'] as Map<String, dynamic>? ?? const {},
    ),
    version: json['profile_version'] as int? ?? 1,
    preferredCatalog: json['preferred_catalog'] as String? ?? 'spotify',
  );

  /// Newline separated lines, kept raw: the simple editor writes it back as is.
  final String displayText;
  final TasteFeatures tasteFeatures;
  final int version;
  final String preferredCatalog;

  ProfilePresentation get presentation => ProfilePresentation.of(this);

  Profile copyWith({
    String? displayText,
    TasteFeatures? tasteFeatures,
    int? version,
    String? preferredCatalog,
  }) => Profile(
    displayText: displayText ?? this.displayText,
    tasteFeatures: tasteFeatures ?? this.tasteFeatures,
    version: version ?? this.version,
    preferredCatalog: preferredCatalog ?? this.preferredCatalog,
  );
}

/// The profile as the screens read it: a statement line, the remaining lines,
/// and the taste lists flattened into thread rows.
class ProfilePresentation {
  const ProfilePresentation({required this.lines, required this.threads});

  factory ProfilePresentation.of(Profile profile) => ProfilePresentation(
    lines: [
      for (final line in profile.displayText.split('\n'))
        if (line.trim().isNotEmpty) line.trim(),
    ],
    threads: profile.tasteFeatures.threads,
  );

  final List<String> lines;
  final Map<String, String> threads;

  String get statement => lines.isEmpty ? '' : lines.first;

  List<String> get body => lines.skip(1).toList(growable: false);
}
