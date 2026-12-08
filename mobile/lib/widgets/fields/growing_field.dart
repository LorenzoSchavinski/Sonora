import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import 'error_shake.dart';

/// Sheet text field: 44 high minimum, taller when the text needs it, focus only tints the border.
class GrowingField extends StatefulWidget {
  const GrowingField({
    required this.label,
    required this.controller,
    this.error,
    this.inputFormatters,
    super.key,
  });

  final String label;
  final TextEditingController controller;
  final List<TextInputFormatter>? inputFormatters;

  /// Non null draws the error border and shakes the control once.
  final String? error;

  @override
  State<GrowingField> createState() => _GrowingFieldState();
}

class _GrowingFieldState extends State<GrowingField> {
  final FocusNode _focus = FocusNode();

  @override
  void initState() {
    super.initState();
    _focus.addListener(() => setState(() {}));
  }

  @override
  void dispose() {
    _focus.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final error = widget.error;
    final focused = _focus.hasFocus;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 6,
      children: [
        Text(
          widget.label.toUpperCase(),
          style: SonoraText.tasteLabel.copyWith(color: colors.moss),
        ),
        ErrorShake(
          error: error,
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 300),
            curve: SonoraCurves.easeOut,
            constraints: const BoxConstraints(minHeight: 44),
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
            decoration: BoxDecoration(
              color: colors.canvas,
              borderRadius: BorderRadius.circular(12),
              border: Border.all(
                color: error != null
                    ? colors.error
                    : focused
                    ? colors.moss
                    : colors.controlBorder,
              ),
              boxShadow: focused && error == null
                  ? [
                      BoxShadow(
                        color: colors.moss.withValues(alpha: 0.12),
                        spreadRadius: 3,
                      ),
                    ]
                  : null,
            ),
            child: TextField(
              controller: widget.controller,
              focusNode: _focus,
              maxLines: null,
              inputFormatters: widget.inputFormatters,
              cursorColor: colors.moss,
              style: SonoraText.body.copyWith(
                fontSize: 16,
                height: 1.35,
                color: colors.ink,
              ),
              decoration: const InputDecoration(
                isCollapsed: true,
                border: InputBorder.none,
              ),
            ),
          ),
        ),
        if (error != null)
          Padding(
            padding: const EdgeInsets.only(left: 4),
            child: Text(
              error,
              style: SonoraText.tiny.copyWith(color: colors.error),
            ),
          ),
      ],
    );
  }
}
