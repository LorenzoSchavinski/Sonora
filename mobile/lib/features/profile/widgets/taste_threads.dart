import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/fields/term_length_formatter.dart';
import '../../../widgets/taste/taste_field_labels.dart';
import 'editable_line.dart';

/// The taste lists as labelled rows; [controllers] make the values editable.
class TasteThreads extends StatelessWidget {
  const TasteThreads({
    required this.threads,
    this.controllers,
    this.unknownTerms = const {},
    super.key,
  });

  final Map<String, String> threads;
  final Map<String, TextEditingController>? controllers;

  /// Rejected terms per list key, when a save was refused.
  final Map<String, String> unknownTerms;

  @override
  Widget build(BuildContext context) {
    final text = AppText.of(context);
    final entries = threads.entries.toList(growable: false);
    return Column(
      // Stretched so the row dividers run the full content width.
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (var i = 0; i < entries.length; i++)
          _Thread(
            index: i,
            label: tasteFieldLabel(text, entries[i].key),
            value: entries[i].value,
            controller: controllers?[entries[i].key],
            error: switch (unknownTerms[entries[i].key]) {
              final terms? => text.editorUnknownTerms(terms),
              null => null,
            },
            last: i == entries.length - 1,
          ),
      ],
    );
  }
}

class _Thread extends StatelessWidget {
  const _Thread({
    required this.index,
    required this.label,
    required this.value,
    required this.controller,
    required this.error,
    required this.last,
  });

  final int index;
  final String label;
  final String value;
  final TextEditingController? controller;
  final String? error;
  final bool last;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Container(
      padding: const EdgeInsets.only(top: 16, bottom: 18),
      decoration: last
          ? null
          : BoxDecoration(
              border: Border(bottom: BorderSide(color: colors.divider)),
            ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            label.toUpperCase(),
            style: SonoraText.tasteLabel.copyWith(color: colors.moss),
          ),
          const SizedBox(height: 6),
          _Underline(index: index),
          const SizedBox(height: 8),
          EditableLine(
            text: value,
            controller: controller,
            error: error,
            inputFormatters: const [TermLengthFormatter()],
            style: SonoraText.body.copyWith(
              fontSize: 21,
              height: 1.3,
              color: colors.prose,
            ),
          ),
        ],
      ),
    );
  }
}

/// Short rule under a taste label, drawn out from the left as the row lands.
class _Underline extends StatefulWidget {
  const _Underline({required this.index});

  final int index;

  @override
  State<_Underline> createState() => _UnderlineState();
}

class _UnderlineState extends State<_Underline>
    with SingleTickerProviderStateMixin {
  static const int _grow = 600;

  late final int _delay = 200 + widget.index * 90;
  late final AnimationController _controller;
  late final CurvedAnimation _line;

  @override
  void initState() {
    super.initState();
    _controller = AnimationController(
      vsync: this,
      duration: Duration(milliseconds: _delay + _grow),
    );
    _line = CurvedAnimation(
      parent: _controller,
      curve: Interval(
        _delay / (_delay + _grow),
        1,
        curve: SonoraCurves.easeOut,
      ),
    );
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!MediaQuery.disableAnimationsOf(context)) _controller.forward();
  }

  @override
  void dispose() {
    _line.dispose();
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final rule = Container(
      width: 28,
      height: 1,
      color: context.colors.moss.withValues(alpha: 0.5),
    );
    if (MediaQuery.disableAnimationsOf(context)) return rule;
    return AnimatedBuilder(
      animation: _line,
      builder: (context, child) => Transform.scale(
        scaleX: _line.value,
        alignment: Alignment.centerLeft,
        child: child,
      ),
      child: rule,
    );
  }
}
