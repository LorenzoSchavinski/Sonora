import 'conversation.dart';
import 'recommendation.dart';
import 'rewrite.dart';
import 'utc_time.dart';

/// Sent as its name; [all] is liked plus unrated, never disliked.
enum LibraryFilter { all, liked, disliked }

/// One stored recommendation row, as the library lists it.
class LibraryItem {
  const LibraryItem({
    required this.recommendationId,
    required this.createdAt,
    required this.recommendation,
    this.verdict,
  });

  factory LibraryItem.fromJson(Map<String, dynamic> json) {
    final stored = StoredRecommendation.fromJson(json);
    return LibraryItem(
      recommendationId: json['recommendation_id'] as int,
      createdAt: parseUtc(json['created_at'] as String),
      recommendation: stored.recommendation,
      verdict: stored.verdict,
    );
  }

  /// The row id the verdict route keys on; the catalog id repeats across rows.
  final int recommendationId;
  final DateTime createdAt;
  final Recommendation recommendation;

  /// Null while the user never voted on the row.
  final Sentiment? verdict;

  LibraryItem copyWith({Sentiment? verdict}) => LibraryItem(
    recommendationId: recommendationId,
    createdAt: createdAt,
    recommendation: recommendation,
    verdict: verdict ?? this.verdict,
  );
}

class LibraryPage {
  const LibraryPage({
    required this.items,
    this.nextCursor,
    this.rewriteOnNextVerdict,
  });

  factory LibraryPage.fromJson(Map<String, dynamic> json) => LibraryPage(
    items: [
      for (final item in json['items'] as List<dynamic>)
        LibraryItem.fromJson(item as Map<String, dynamic>),
    ],
    nextCursor: json['next_cursor'] as int?,
    rewriteOnNextVerdict: json['rewrite_on_next_verdict'] as bool?,
  );

  final List<LibraryItem> items;

  /// Null on the last page.
  final int? nextCursor;

  /// Whether the next verdict will rewrite the profile; only the first page carries it.
  final bool? rewriteOnNextVerdict;
}

/// A library verdict's answer: the rewrite it ran, if any, and whether the next one will run one.
class VerdictResult {
  const VerdictResult({
    this.rewrite = RewriteFields.none,
    this.rewriteOnNextVerdict = false,
  });

  factory VerdictResult.fromJson(Map<String, dynamic> json) => VerdictResult(
    rewrite: RewriteFields.fromJson(json),
    rewriteOnNextVerdict: json['rewrite_on_next_verdict'] as bool,
  );

  final RewriteFields rewrite;
  final bool rewriteOnNextVerdict;
}
