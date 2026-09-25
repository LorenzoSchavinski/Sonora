import 'json_lists.dart';
import 'profile.dart';
import 'rewrite.dart';

/// The taste_features lists a proposal moves terms in and out of, in the order
/// the card renders them.
const featureLists = ['genres', 'artists_core', 'instruments', 'avoid'];

/// The terms one taste list gains and loses.
class FeatureMoves {
  const FeatureMoves({this.add = const [], this.remove = const []});

  factory FeatureMoves.fromJson(Map<String, dynamic> json) => FeatureMoves(
    add: stringList(json['add']),
    remove: stringList(json['remove']),
  );

  final List<String> add;
  final List<String> remove;

  bool get isEmpty => add.isEmpty && remove.isEmpty;
}

/// The profile as it reads once the proposal is accepted unedited.
class ProposedProfile {
  const ProposedProfile({
    this.displayText = '',
    this.features = const TasteFeatures(),
  });

  factory ProposedProfile.fromJson(Map<String, dynamic> json) =>
      ProposedProfile(
        displayText: json['display_text'] as String? ?? '',
        features: TasteFeatures.fromJson(json),
      );

  /// In the language the user reads the profile in.
  final String displayText;
  final TasteFeatures features;
}

class Proposal {
  const Proposal({
    required this.id,
    required this.summary,
    this.conversationId,
    this.added = const [],
    this.removed = const [],
    this.features = const {},
    this.proposed = const ProposedProfile(),
  });

  factory Proposal.fromJson(Map<String, dynamic> json) {
    final features = json['features'];
    return Proposal(
      id: json['id'] as int,
      summary: json['summary'] as String,
      conversationId: json['conversation_id'] as int?,
      added: stringList(json['added']),
      removed: stringList(json['removed']),
      features: {
        for (final list in featureLists)
          list: FeatureMoves.fromJson(
            features is Map<String, dynamic>
                ? features[list] as Map<String, dynamic>? ?? const {}
                : const {},
          ),
      },
      proposed: ProposedProfile.fromJson(
        json['proposed'] as Map<String, dynamic>? ?? const {},
      ),
    );
  }

  final int id;

  /// The backend's rendering of the same diff, shown when it carries no lines.
  final String summary;

  /// The conversation holding the proposal; only the 409 body and `/me` name it.
  final int? conversationId;

  /// Display lines the profile gains and loses.
  final List<String> added;
  final List<String> removed;
  final Map<String, FeatureMoves> features;

  /// What the edit sheet starts from.
  final ProposedProfile proposed;

  FeatureMoves moves(String list) => features[list] ?? const FeatureMoves();

  bool get hasDiff =>
      added.isNotEmpty ||
      removed.isNotEmpty ||
      features.values.any((moves) => !moves.isEmpty);
}

/// The user's edits to a proposal, applied over its values on accept.
class EditedValues {
  const EditedValues({
    this.displayText,
    this.genres,
    this.instruments,
    this.artistsCore,
    this.avoid,
  });

  final String? displayText;
  final List<String>? genres;
  final List<String>? instruments;
  final List<String>? artistsCore;
  final List<String>? avoid;

  bool get isEmpty =>
      displayText == null &&
      genres == null &&
      instruments == null &&
      artistsCore == null &&
      avoid == null;

  Map<String, dynamic> toJson() => {
    if (displayText != null) 'display_text': displayText,
    if (genres != null) 'genres': genres,
    if (instruments != null) 'instruments': instruments,
    if (artistsCore != null) 'artists_core': artistsCore,
    if (avoid != null) 'avoid': avoid,
  };
}

class ConfirmResult {
  const ConfirmResult({required this.accepted, required this.rewrite});

  factory ConfirmResult.fromJson(Map<String, dynamic> json) => ConfirmResult(
    accepted: json['status'] == 'accepted',
    rewrite: RewriteFields.fromJson(json),
  );

  final bool accepted;
  final RewriteFields rewrite;
}
