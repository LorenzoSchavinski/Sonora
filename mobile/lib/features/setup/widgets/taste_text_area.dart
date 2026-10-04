import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';

/// The describe box: fills the height it is given and counts what is written.
class TasteTextArea extends StatefulWidget {
  const TasteTextArea({required this.controller, this.error, super.key});

  static const int maxLength = 500;

  final TextEditingController controller;
  final String? error;

  @override
  State<TasteTextArea> createState() => _TasteTextAreaState();
}

class _TasteTextAreaState extends State<TasteTextArea> {
  final FocusNode _focus = FocusNode();
  Timer? _scrollTimer;

  @override
  void initState() {
    super.initState();
    _focus.addListener(_onFocusChange);
  }

  void _onFocusChange() {
    setState(() {});
    _scrollTimer?.cancel();
    if (!_focus.hasFocus) return;
    // Lets the keyboard's resize settle before scrolling the field into view.
    _scrollTimer = Timer(const Duration(milliseconds: 300), () {
      if (mounted) {
        Scrollable.ensureVisible(
          context,
          duration: const Duration(milliseconds: 200),
        );
      }
    });
  }

  @override
  void dispose() {
    _scrollTimer?.cancel();
    _focus.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final error = widget.error;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      spacing: SonoraSpacing.s8,
      children: [
        Expanded(
          child: Stack(
            fit: StackFit.expand,
            children: [
              Container(
                decoration: BoxDecoration(
                  color: colors.surfaceInput,
                  borderRadius: BorderRadius.circular(SonoraRadii.card),
                  border: Border.all(
                    color: error != null
                        ? colors.error
                        : _focus.hasFocus
                        ? colors.moss
                        : colors.controlBorder,
                  ),
                ),
                padding: const EdgeInsets.all(22),
                child: TextField(
                  controller: widget.controller,
                  focusNode: _focus,
                  maxLines: null,
                  expands: true,
                  textAlignVertical: TextAlignVertical.top,
                  cursorColor: colors.moss,
                  inputFormatters: [
                    LengthLimitingTextInputFormatter(TasteTextArea.maxLength),
                  ],
                  style: SonoraText.bubble.copyWith(
                    height: 1.35,
                    color: colors.ink,
                  ),
                  decoration: InputDecoration(
                    isCollapsed: true,
                    border: InputBorder.none,
                    hintText: AppText.of(context).setupTasteHint,
                    hintStyle: SonoraText.bubble.copyWith(
                      height: 1.35,
                      color: colors.placeholder,
                    ),
                  ),
                ),
              ),
              Positioned(
                right: 18,
                bottom: 14,
                child: ValueListenableBuilder<TextEditingValue>(
                  valueListenable: widget.controller,
                  builder: (context, value, _) => Text(
                    '${value.text.length}/${TasteTextArea.maxLength}',
                    style: SonoraText.explanation.copyWith(color: colors.text3),
                  ),
                ),
              ),
            ],
          ),
        ),
        if (error != null)
          Padding(
            padding: const EdgeInsets.only(left: 4),
            child: Text(
              error,
              style: SonoraText.explanation.copyWith(color: colors.error),
            ),
          ),
      ],
    );
  }
}
