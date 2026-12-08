import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:go_router/go_router.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../../api/models/library.dart';
import '../../../api/models/recommendation.dart';
import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../widgets/icons/icons.dart';
import 'cover.dart';

/// One grid cell: tap opens the detail pager, long press the track's link.
class LibraryTile extends StatelessWidget {
  const LibraryTile({required this.item, required this.verdict, super.key});

  final LibraryItem item;

  /// The verdict shown, a pending write's included.
  final Sentiment? verdict;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final track = item.recommendation;
    final url = track.externalUrl;
    final shown = verdict;
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onTap: () {
        // Otherwise the search field regains focus, and the keyboard, on return.
        FocusManager.instance.primaryFocus?.unfocus();
        unawaited(context.push('/library/track?id=${item.recommendationId}'));
      },
      onLongPress: url == null
          ? null
          : () {
              unawaited(HapticFeedback.lightImpact());
              unawaited(launchUrl(Uri.parse(url)));
            },
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          AspectRatio(
            aspectRatio: 1,
            child: Stack(
              fit: StackFit.expand,
              children: [
                Cover(url: track.coverUrl, radius: SonoraRadii.art),
                if (shown != null)
                  Positioned(top: 6, right: 6, child: _VerdictBadge(shown)),
              ],
            ),
          ),
          const SizedBox(height: 7),
          Text(
            track.title,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: SonoraText.tiny.copyWith(fontSize: 14, color: colors.ink),
          ),
          Text(
            track.artist,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: SonoraText.tiny.copyWith(color: colors.text2),
          ),
        ],
      ),
    );
  }
}

class _VerdictBadge extends StatelessWidget {
  const _VerdictBadge(this.verdict);

  final Sentiment verdict;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Container(
      width: 24,
      height: 24,
      decoration: BoxDecoration(color: colors.moss, shape: BoxShape.circle),
      child: Center(
        child: SonoraIcon(
          verdict == Sentiment.positive
              ? SonoraGlyph.like
              : SonoraGlyph.dislike,
          size: 13,
          color: colors.onMoss,
        ),
      ),
    );
  }
}
