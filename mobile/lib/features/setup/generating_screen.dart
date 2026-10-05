import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../api/api_error.dart';
import '../../api/models/generation_job.dart';
import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/error_text.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/generate_request_provider.dart';
import '../../state/generation_controller.dart';
import '../../state/profile_controller.dart';
import '../../widgets/brand/wordmark.dart';
import '../../widgets/layout/screen_header.dart';
import '../../widgets/motion/rise_in.dart';
import '../../widgets/progress/progress_steps.dart';
import 'widgets/floating_record.dart';
import 'widgets/generating_failure.dart';

class GeneratingScreen extends ConsumerStatefulWidget {
  const GeneratingScreen({super.key});

  @override
  ConsumerState<GeneratingScreen> createState() => _GeneratingScreenState();
}

class _GeneratingScreenState extends ConsumerState<GeneratingScreen> {
  /// Null when a job an earlier run started is being resumed, which no longer
  /// knows what it was started from.
  late final GenerationSource? _source;

  /// Replaces the polled step once the job succeeds, so the last one finishes
  /// on screen even when the saving stage was too quick to be polled.
  int? _finalStep;

  @override
  void initState() {
    super.initState();
    final request = ref.read(generateRequestProvider);
    _source = request?.source;
    if (request == null) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      // Clear it once mounted: nothing after this build needs it in the provider.
      ref.read(generateRequestProvider.notifier).state = null;
      final generation = ref.read(generationProvider.notifier);
      unawaited(switch (request.source) {
        GenerationSource.description => generation.generateFromText(
          request.value,
        ),
        GenerationSource.playlist => generation.generateFromPlaylist(
          request.value,
        ),
      });
    });
  }

  List<String> _stepLabels(AppText text, GenerationSource? source) => [
    source == GenerationSource.playlist
        ? text.generatingStepOpening
        : text.generatingStepReading,
    text.generatingStepThreads,
    text.generatingStepWriting,
  ];

  /// Pulses the last step, ticks it, then holds the finished list before review.
  Future<void> _finish() async {
    final last = _stepOf(GenerationStage.saving);
    setState(() => _finalStep = last);
    await Future<void>.delayed(ProgressSteps.pulse);
    if (!mounted) return;
    setState(() => _finalStep = last + 1);
    await Future<void>.delayed(const Duration(seconds: 3));
    if (mounted) context.go('/review');
  }

  @override
  Widget build(BuildContext context) {
    final text = AppText.of(context);
    ref.listen(profileProvider, (_, next) {
      if (next.value?.profile != null && _finalStep == null) {
        unawaited(_finish());
      }
    });
    final generation = ref.watch(generationProvider);
    final error = generation?.error;
    final progress = generation?.valueOrNull;
    // Back is held once the job succeeded: a pop there would skip review.
    return PopScope(
      canPop: _finalStep == null,
      child: Scaffold(
        body: Padding(
          padding: SonoraSpacing.screenPadding(context),
          // Scrollable so a transient keyboard-close inset resize can never overflow.
          child: SingleChildScrollView(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                const RiseIn(
                  index: 0,
                  child: ScreenHeader(title: Wordmark(small: true)),
                ),
                if (error != null)
                  GeneratingFailure(
                    message: _failureText(text, error),
                    onRetry: () => context.go('/setup'),
                  )
                else ...[
                  const RiseIn(
                    index: 1,
                    child: Padding(
                      padding: EdgeInsets.only(top: 60, bottom: 20),
                      child: Center(child: FloatingRecord()),
                    ),
                  ),
                  RiseIn(
                    index: 2,
                    child: Text(
                      text.generatingHeadline,
                      textAlign: TextAlign.center,
                      style: SonoraText.pageHeadline.copyWith(
                        color: context.colors.ink,
                      ),
                    ),
                  ),
                  RiseIn(
                    index: 3,
                    child: Padding(
                      padding: const EdgeInsets.only(top: 32),
                      child: Center(
                        child: SizedBox(
                          width: 240,
                          child: ProgressSteps(
                            labels: _stepLabels(
                              text,
                              progress?.source ?? _source,
                            ),
                            active: _finalStep ?? _stepOf(progress?.stage),
                            caption: _caption(progress),
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// Which of the three labels a backend stage stands under.
int _stepOf(GenerationStage? stage) => switch (stage) {
  null || GenerationStage.fetching || GenerationStage.enriching => 0,
  GenerationStage.writing => 1,
  GenerationStage.saving => 2,
};

/// Enrichment is the only stage that can count its work.
String? _caption(GenerationProgress? progress) => switch (progress) {
  GenerationProgress(
    stage: GenerationStage.enriching,
    :final done,
    :final total?,
  ) =>
    '$done/$total',
  _ => null,
};

String _failureText(AppText text, Object error) => switch (error) {
  GenerationFailure(:final code, :final message) =>
    _codeText(text, code) ?? message ?? text.generatingInterrupted,
  ApiError(:final message, :final kind) =>
    message ?? clientErrorText(text, kind) ?? text.generatingGenericFailure,
  _ => text.generatingGenericFailure,
};

/// Localized copy for a backend failure code; null for an unknown one, so
/// the caller falls back to the server's own message.
String? _codeText(AppText text, String? code) => switch (code) {
  'profile_llm_failed' => text.generatingGenericFailure,
  'too_few_tracks' => text.generatingErrorTooFewTracks,
  'playlist_invalid' => text.generatingErrorPlaylistInvalid,
  'playlist_unreachable' => text.generatingErrorPlaylistUnreachable,
  'internal' => text.generatingErrorInternal,
  _ => null,
};
