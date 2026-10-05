import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../api/api_error.dart';
import '../../../api/models/turn_stage.dart';
import '../../../app/theme/tokens.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../state/api_provider.dart';
import '../../../state/chat_controller.dart';
import '../../../widgets/icons/icons.dart';
import '../../../widgets/motion/rise_in.dart';
import '../../../widgets/progress/progress_steps.dart';
import 'typing_dots.dart';

/// The pending reply's bubble; a tap unfolds the step the turn is on.
class TurnProgress extends ConsumerStatefulWidget {
  const TurnProgress({super.key});

  @override
  ConsumerState<TurnProgress> createState() => _TurnProgressState();
}

class _TurnProgressState extends ConsumerState<TurnProgress> {
  static const _interval = Duration(seconds: 1);
  static const _unfold = Duration(milliseconds: 300);

  Timer? _timer;
  TurnStage? _stage;
  bool _expanded = false;
  bool _polling = false;

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  void _toggle() {
    setState(() => _expanded = !_expanded);
    _timer?.cancel();
    _timer = null;
    if (!_expanded) return;
    unawaited(_poll());
    _timer = Timer.periodic(_interval, (_) => _poll());
  }

  Future<void> _poll() async {
    final id = ref.read(chatProvider).conversationId;
    // A new chat's first turn has no id until the conversation is created.
    if (_polling || id == null) return;
    _polling = true;
    try {
      final stage = await ref.read(apiProvider).turnProgress(id);
      // Null comes before a step or after the turn; keep the last seen step.
      if (mounted && stage != null) setState(() => _stage = stage);
    } on ApiError {
      // A missed poll keeps the last step on screen.
    } finally {
      _polling = false;
    }
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Semantics(
          button: true,
          expanded: _expanded,
          label: text.turnStageWorking,
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: _toggle,
            child: Row(
              mainAxisSize: MainAxisSize.min,
              spacing: 8,
              children: [
                const TypingDots(),
                AnimatedRotation(
                  turns: _expanded ? 0.5 : 0,
                  duration: _unfold,
                  curve: SonoraCurves.easeOut,
                  child: SonoraIcon(
                    SonoraGlyph.chevronDown,
                    size: 16,
                    color: colors.text3,
                  ),
                ),
              ],
            ),
          ),
        ),
        AnimatedSize(
          duration: _unfold,
          curve: SonoraCurves.easeOut,
          alignment: Alignment.topLeft,
          child: SizedBox(
            width: double.infinity,
            child: _expanded
                ? RiseIn(
                    index: 0,
                    child: Padding(
                      padding: const EdgeInsets.fromLTRB(20, 10, 20, 4),
                      // Before the first poll lands the first step runs.
                      child: ProgressSteps(
                        labels: [
                          for (final step in TurnStage.values)
                            _label(text, step),
                        ],
                        active: _stage?.index ?? 0,
                        compact: true,
                      ),
                    ),
                  )
                : null,
          ),
        ),
      ],
    );
  }
}

String _label(AppText text, TurnStage stage) => switch (stage) {
  TurnStage.understanding => text.turnStageUnderstanding,
  TurnStage.searching => text.turnStageSearching,
  TurnStage.writing => text.turnStageWriting,
};
