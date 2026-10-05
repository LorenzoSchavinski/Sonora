import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../icons/icons.dart';

/// Ordered steps: everything before [active] is done, [active] pulses.
class ProgressSteps extends StatelessWidget {
  const ProgressSteps({
    required this.labels,
    required this.active,
    this.caption,
    this.compact = false,
    super.key,
  });

  /// One sweep of the active step's pulse.
  static const Duration pulse = Duration(milliseconds: 600);

  final List<String> labels;
  final int active;

  /// Sits under the active step, for a stage that can count its work.
  final String? caption;

  /// Smaller text and marks, for an inline panel.
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final markSize = compact ? 14.0 : 18.0;
    final markGap = compact ? 10.0 : SonoraSpacing.s12;
    final labelStyle = compact
        ? SonoraText.explanation
        : SonoraText.body.copyWith(fontSize: 16);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: compact ? 6 : 14,
      children: [
        for (var i = 0; i < labels.length; i++)
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                spacing: markGap,
                children: [
                  _StepMark(
                    done: i < active,
                    active: i == active,
                    size: markSize,
                  ),
                  Expanded(
                    child: Text(
                      labels[i],
                      style: labelStyle.copyWith(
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
                  padding: EdgeInsets.only(left: markSize + markGap, top: 4),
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
  const _StepMark({
    required this.done,
    required this.active,
    required this.size,
  });

  final bool done;
  final bool active;
  final double size;

  @override
  State<_StepMark> createState() => _StepMarkState();
}

class _StepMarkState extends State<_StepMark>
    with SingleTickerProviderStateMixin {
  late final AnimationController _pulse = AnimationController(
    vsync: this,
    duration: ProgressSteps.pulse,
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
            width: widget.size,
            height: widget.size,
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
                      size: widget.size * 5 / 9,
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
