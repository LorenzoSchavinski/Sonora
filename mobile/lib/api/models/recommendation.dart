enum Sentiment { positive, negative }

class Recommendation {
  const Recommendation({
    required this.id,
    required this.title,
    required this.artist,
    required this.source,
    required this.reason,
    this.coverUrl,
    this.previewUrl,
    this.externalUrl,
    this.sourceId,
  });

  factory Recommendation.fromJson(Map<String, dynamic> json) {
    // A stored row holds "" when the catalog had no link.
    final externalUrl = json['external_url'] as String?;
    return Recommendation(
      id: json['id'] as String,
      title: json['title'] as String,
      artist: json['artist'] as String,
      source: json['source'] as String,
      reason: json['reason'] as String? ?? '',
      coverUrl: json['cover_url'] as String?,
      previewUrl: json['preview_url'] as String?,
      externalUrl: externalUrl == null || externalUrl.isEmpty
          ? null
          : externalUrl,
      sourceId: json['source_id'] as String?,
    );
  }

  final String id;
  final String title;
  final String artist;
  final String source;
  final String reason;
  final String? coverUrl;
  final String? previewUrl;
  final String? externalUrl;
  final String? sourceId;
}
