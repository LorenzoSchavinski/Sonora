import 'dart:math' as math;

import 'package:cached_network_image/cached_network_image.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../../api/models/recommendation.dart';
import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../state/chat_controller.dart';
import '../../../state/chat_entry.dart';
import '../../../state/preview/controller.dart';
import '../../../state/preview/player.dart';
import '../../../widgets/icons/icons.dart';

class RecommendationCard extends ConsumerWidget {
  const RecommendationCard({required this.entry, super.key});

  final RecommendationEntry entry;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.colors;
    final item = entry.item;
    final liked = entry.verdict == Sentiment.positive;
    return Opacity(
      opacity: entry.verdict == Sentiment.negative ? 0.55 : 1,
      child: GestureDetector(
        onTap: _open,
        child: Container(
          padding: const EdgeInsets.all(10),
          decoration: BoxDecoration(
            color: colors.surfaceCard,
            border: Border.all(
              color: liked
                  ? colors.moss.withValues(alpha: 0.45)
                  : colors.divider,
            ),
            borderRadius: BorderRadius.circular(SonoraRadii.card),
          ),
          child: Stack(
            children: [
              Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                spacing: 12,
                children: [
                  _Art(url: item.coverUrl),
                  Expanded(child: _body(context, ref)),
                ],
              ),
              Positioned(top: 2, right: 2, child: _Badge(source: item.source)),
            ],
          ),
        ),
      ),
    );
  }

  Widget _body(BuildContext context, WidgetRef ref) {
    final colors = context.colors;
    final text = AppText.of(context);
    final item = entry.item;
    final chat = ref.read(chatProvider.notifier);
    final preview = ref.watch(previewProvider);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Padding(
          padding: const EdgeInsets.only(right: 36),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                item.title,
                style: SonoraText.songTitle.copyWith(color: colors.ink),
              ),
              const SizedBox(height: 3),
              Text(
                item.artist,
                style: SonoraText.artist.copyWith(color: colors.text2),
              ),
              Container(
                width: 18,
                height: 1,
                margin: const EdgeInsets.only(top: 10, bottom: 8),
                color: colors.controlBorder,
              ),
              Text(
                item.reason,
                style: SonoraText.explanation.copyWith(color: colors.text2),
              ),
              if (preview.unavailable.contains(entry.id))
                Padding(
                  padding: const EdgeInsets.only(top: 6),
                  child: Text(
                    text.previewUnavailable,
                    style: SonoraText.tiny.copyWith(color: colors.text3),
                  ),
                ),
            ],
          ),
        ),
        const SizedBox(height: 10),
        // Full width so play pins to the right edge; Wrap, not Row, because at
        // narrow widths the controls fold instead of overflowing.
        SizedBox(
          width: double.infinity,
          child: Wrap(
            alignment: WrapAlignment.spaceBetween,
            runSpacing: 4,
            children: [
              Row(
                mainAxisSize: MainAxisSize.min,
                spacing: 10,
                children: [
                  _Verdict(
                    glyph: SonoraGlyph.like,
                    label: text.likeLabel,
                    pressed: entry.verdict == Sentiment.positive,
                    turns: -8 / 360,
                    onTap: () => chat.setVerdict(entry, Sentiment.positive),
                  ),
                  _Verdict(
                    glyph: SonoraGlyph.dislike,
                    label: text.dislikeLabel,
                    pressed: entry.verdict == Sentiment.negative,
                    turns: 8 / 360,
                    onTap: () => chat.setVerdict(entry, Sentiment.negative),
                  ),
                ],
              ),
              _play(preview, ref),
            ],
          ),
        ),
      ],
    );
  }

  Widget _play(PreviewState preview, WidgetRef ref) {
    if (preview.loading && preview.currentEntryId == entry.id) {
      return const _Play(
        playing: false,
        progress: 0,
        loading: true,
        onTap: null,
      );
    }
    final url = entry.item.previewUrl;
    final onTap = url == null || preview.unavailable.contains(entry.id)
        ? null
        : () => ref.read(previewProvider.notifier).toggle(entry.id, url);
    if (!preview.isPlaying(entry.id)) {
      return _Play(playing: false, progress: 0, onTap: onTap);
    }
    final player = ref.watch(previewPlayerProvider);
    return StreamBuilder<Duration>(
      stream: player.positionStream,
      builder: (context, snapshot) => _Play(
        playing: true,
        progress: _fraction(snapshot.data, player.duration),
        onTap: onTap,
      ),
    );
  }

  Future<void> _open() async {
    final url = entry.item.externalUrl;
    if (url != null) await launchUrl(Uri.parse(url));
  }
}

double _fraction(Duration? position, Duration? total) {
  if (position == null || total == null || total == Duration.zero) return 0;
  final done = position.inMilliseconds / total.inMilliseconds;
  return done > 1 ? 1 : done;
}

class _Art extends StatelessWidget {
  const _Art({required this.url});

  final String? url;

  @override
  Widget build(BuildContext context) {
    final path = url;
    return Container(
      width: 96,
      height: 96,
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        color: context.colors.surfacePanel,
        borderRadius: BorderRadius.circular(SonoraRadii.art),
      ),
      child: path == null
          ? null
          : CachedNetworkImage(
              imageUrl: path,
              fit: BoxFit.cover,
              memCacheWidth: (96 * MediaQuery.devicePixelRatioOf(context))
                  .round(),
            ),
    );
  }
}

class _Badge extends StatelessWidget {
  const _Badge({required this.source});

  final String source;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final apple = source == 'itunes';
    return Container(
      width: 30,
      height: 30,
      decoration: BoxDecoration(
        color: apple ? colors.apple : colors.moss,
        borderRadius: BorderRadius.circular(apple ? 8 : 15),
      ),
      child: Center(
        child: SonoraIcon(
          switch (source) {
            'spotify' => SonoraGlyph.spotify,
            'itunes' => SonoraGlyph.apple,
            'deezer' => SonoraGlyph.deezer,
            'youtube' => SonoraGlyph.youtube,
            _ => SonoraGlyph.note,
          },
          size: 18,
          color: Colors.white,
        ),
      ),
    );
  }
}

class _Verdict extends StatelessWidget {
  const _Verdict({
    required this.glyph,
    required this.label,
    required this.pressed,
    required this.turns,
    required this.onTap,
  });

  final SonoraGlyph glyph;
  final String label;
  final bool pressed;

  /// Tilt applied to the glyph once the verdict is set.
  final double turns;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Semantics(
      button: true,
      label: label,
      selected: pressed,
      child: GestureDetector(
        onTap: onTap,
        child: SizedBox(
          width: 44,
          height: 44,
          child: Center(
            child: AnimatedContainer(
              width: 40,
              height: 40,
              duration: const Duration(milliseconds: 200),
              decoration: BoxDecoration(
                color: pressed ? colors.moss : Colors.transparent,
                border: Border.all(color: pressed ? colors.moss : colors.ink),
                shape: BoxShape.circle,
              ),
              child: Center(
                child: AnimatedRotation(
                  turns: pressed ? turns : 0,
                  duration: const Duration(milliseconds: 250),
                  curve: SonoraCurves.spring,
                  child: AnimatedScale(
                    scale: pressed ? 1.1 : 1,
                    duration: const Duration(milliseconds: 250),
                    curve: SonoraCurves.spring,
                    child: SonoraIcon(
                      glyph,
                      size: 18,
                      color: pressed ? colors.onMoss : colors.ink,
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _Play extends StatelessWidget {
  const _Play({
    required this.playing,
    required this.progress,
    required this.onTap,
    this.loading = false,
  });

  final bool playing;
  final double progress;
  final bool loading;

  /// Null while the track has no preview or a tap is already in flight.
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Semantics(
      button: true,
      label: AppText.of(context).playPreviewLabel,
      child: Opacity(
        opacity: onTap == null && !loading ? 0.35 : 1,
        child: GestureDetector(
          onTap: onTap,
          child: SizedBox(
            width: 44,
            height: 44,
            child: Stack(
              clipBehavior: Clip.none,
              alignment: Alignment.center,
              children: [
                if (playing)
                  SizedBox(
                    width: 50,
                    height: 50,
                    child: CustomPaint(
                      painter: _ProgressRing(progress, colors.moss),
                    ),
                  ),
                Container(
                  width: 40,
                  height: 40,
                  decoration: BoxDecoration(
                    color: colors.moss,
                    shape: BoxShape.circle,
                  ),
                  child: Center(
                    child: loading
                        ? SizedBox(
                            width: 14,
                            height: 14,
                            child: CircularProgressIndicator(
                              strokeWidth: 2,
                              color: colors.onMoss,
                            ),
                          )
                        : Padding(
                            padding: EdgeInsets.only(left: playing ? 0 : 2),
                            child: SonoraIcon(
                              playing ? SonoraGlyph.pause : SonoraGlyph.play,
                              size: 14,
                              color: colors.onMoss,
                            ),
                          ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _ProgressRing extends CustomPainter {
  const _ProgressRing(this.progress, this.color);

  final double progress;
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    canvas.drawArc(
      Rect.fromLTWH(1.5, 1.5, size.width - 3, size.height - 3),
      -math.pi / 2,
      2 * math.pi * progress,
      false,
      Paint()
        ..color = color
        ..style = PaintingStyle.stroke
        ..strokeWidth = 3,
    );
  }

  @override
  bool shouldRepaint(_ProgressRing oldDelegate) =>
      oldDelegate.progress != progress || oldDelegate.color != color;
}
