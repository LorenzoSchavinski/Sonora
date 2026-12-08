import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../../api/models/library.dart';
import '../../../api/models/recommendation.dart';
import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/buttons/primary_button.dart';
import '../../../widgets/icons/icons.dart';
import '../../../widgets/track/track_source.dart';
import '../../../widgets/track/verdict_button.dart';
import 'cover.dart';

/// One page of the detail pager: the track, why it was picked, its verdict, and
/// its link pinned below the scrolling content.
class TrackDetail extends StatelessWidget {
  const TrackDetail({
    required this.item,
    required this.verdict,
    required this.onVerdict,
    super.key,
  });

  final LibraryItem item;

  /// The verdict shown, a pending write's included.
  final Sentiment? verdict;

  /// Null disables the verdict buttons.
  final ValueChanged<Sentiment>? onVerdict;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    final track = item.recommendation;
    final url = track.externalUrl;
    final onVerdict = this.onVerdict;
    final date = DateFormat.yMMMd(
      Localizations.localeOf(context).toLanguageTag(),
    ).format(item.createdAt.toLocal());
    final meta = SonoraText.tiny.copyWith(color: colors.text3);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Expanded(
          child: SingleChildScrollView(
            padding: const EdgeInsets.only(top: 18, bottom: 24),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                AspectRatio(
                  aspectRatio: 1,
                  child: Cover(url: track.coverUrl, radius: SonoraRadii.card),
                ),
                const SizedBox(height: 22),
                Row(
                  spacing: 10,
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        spacing: 4,
                        children: [
                          Text(
                            track.title,
                            style: SonoraText.sectionHeadline.copyWith(
                              color: colors.ink,
                            ),
                          ),
                          Text(
                            track.artist,
                            style: SonoraText.artist.copyWith(
                              fontSize: 17,
                              color: colors.text2,
                            ),
                          ),
                        ],
                      ),
                    ),
                    for (final sentiment in Sentiment.values)
                      VerdictButton(
                        sentiment: sentiment,
                        pressed: verdict == sentiment,
                        onTap: onVerdict == null
                            ? null
                            : () => onVerdict(sentiment),
                      ),
                  ],
                ),
                const SizedBox(height: 10),
                Row(
                  spacing: 6,
                  children: [
                    Text('$date ·', style: meta),
                    SonoraIcon(
                      sourceGlyph(track.source),
                      size: 14,
                      color: colors.text3,
                    ),
                    Text(sourceName(track.source), style: meta),
                  ],
                ),
                if (track.reason.isNotEmpty) ...[
                  const SizedBox(height: 18),
                  Text(
                    track.reason,
                    style: SonoraText.body.copyWith(color: colors.prose),
                  ),
                ],
              ],
            ),
          ),
        ),
        if (url != null)
          Padding(
            padding: const EdgeInsets.only(top: 12),
            child: PrimaryButton(
              label: text.listenOn(sourceName(track.source)),
              leadingGlyph: sourceGlyph(track.source),
              onPressed: () => launchUrl(Uri.parse(url)),
            ),
          ),
      ],
    );
  }
}
