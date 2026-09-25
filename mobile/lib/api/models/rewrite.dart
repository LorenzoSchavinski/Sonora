/// The rewrite block every profile touching endpoint merges into its response.
class RewriteFields {
  const RewriteFields({
    this.rewritten = false,
    this.displayText,
    this.profileVersion,
  });

  factory RewriteFields.fromJson(Map<String, dynamic> json) => RewriteFields(
    rewritten: json['profile_rewritten'] as bool? ?? false,
    displayText: json['display_text'] as String?,
    profileVersion: json['profile_version'] as int?,
  );

  static const none = RewriteFields();

  final bool rewritten;
  final String? displayText;
  final int? profileVersion;
}
