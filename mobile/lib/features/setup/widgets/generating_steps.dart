import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../widgets/icons/icons.dart';

/// The three sketching steps: everything before [active] is done, [active] pulses.
class GeneratingSteps extends StatelessWidget {
  const GeneratingSteps({
    required this.labels,
    required this.active,
    this.caption,
    super.key,
  });

  /// One sweep of the active step's pulse.
  static const Duration pulse = Duration(milliseconds: 600);

  final List<String> labels;
  final int active;

  /// Sits under the active step, for a stage that can count its work.
  final String? caption;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 14,
      children: [
        for (var i = 0; i < labels.length; i++)
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                spacing: SonoraSpacing.s12,
                children: [
                  _StepMark(done: i < active, active: i == active),
                  Expanded(
                    child: Text(
                      labels[i],
                      style: SonoraText.body.copyWith(
                        fontSize: 16,
                        color: i == active
                            ? colors.ink
                            : i < active
                            ? colors.text2
                            : colors.text3,
                      ),
                    ),
                  ),
                ],
              ),
              if (i == active && caption != null)
                Padding(
                  padding: const EdgeInsets.only(left: 30, top: 4),
                  child: Text(
                    caption!,
                    style: SonoraText.tiny.copyWith(color: colors.text3),
                  ),
                ),
            ],
          ),
      ],
    );
  }
}

class _StepMark extends StatefulWidget {
  const _StepMark({required this.done, required this.active});

  final bool done;
  final bool active;

  @override
  State<_StepMark> createState() => _StepMarkState();
}

class _StepMarkState extends State<_StepMark>
    with SingleTickerProviderStateMixin {
  late final AnimationController _pulse = AnimationController(
    vsync: this,
    duration: GeneratingSteps.pulse,
  );

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _syncPulse();
  }

  @override
  void didUpdateWidget(_StepMark oldWidget) {
    super.didUpdateWidget(oldWidget);
    _syncPulse();
  }

  void _syncPulse() {
    final pulsing = widget.active && !MediaQuery.disableAnimationsOf(context);
    if (pulsing && !_pulse.isAnimating) {
      _pulse.repeat(reverse: true);
    } else if (!pulsing) {
      _pulse.stop();
    }
  }

  @override
  void dispose() {
    _pulse.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return RepaintBoundary(
      child: AnimatedBuilder(
        animation: _pulse,
        builder: (context, _) {
          final t = Curves.easeInOut.transform(_pulse.value);
          return Container(
            width: 18,
            height: 18,
            decoration: BoxDecoration(
              shape: BoxShape.circle,
              color: widget.done ? colors.moss : null,
              border: Border.all(
                color: widget.done || widget.active
                    ? colors.moss
                    : colors.controlBorder,
              ),
              boxShadow: widget.active
                  ? [
                      BoxShadow(
                        color: colors.moss.withValues(alpha: 0.35 * (1 - t)),
                        spreadRadius: 5 * t,
                      ),
                    ]
                  : null,
            ),
            child: widget.done
                ? Center(
                    child: SonoraIcon(
                      SonoraGlyph.check,
                      size: 10,
                      color: colors.onMoss,
                    ),
                  )
                : null,
          );
        },
      ),
    );
  }
}
