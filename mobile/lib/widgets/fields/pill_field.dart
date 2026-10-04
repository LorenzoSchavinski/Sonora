import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../icons/icons.dart';
import 'error_shake.dart';

class PillField extends StatefulWidget {
  const PillField({
    required this.label,
    required this.controller,
    this.placeholder,
    this.leading,
    this.password = false,
    this.keyboardType,
    this.error,
    this.onSubmitted,
    super.key,
  });

  final String label;
  final TextEditingController controller;
  final String? placeholder;
  final Widget? leading;

  /// Obscures the entry and adds the eye toggle.
  final bool password;
  final TextInputType? keyboardType;

  /// Non null draws the error border and shakes the control once.
  final String? error;
  final ValueChanged<String>? onSubmitted;

  @override
  State<PillField> createState() => _PillFieldState();
}

class _PillFieldState extends State<PillField> {
  final FocusNode _focus = FocusNode();
  late bool _obscured = widget.password;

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
    final control = Container(
      height: 54,
      padding: const EdgeInsets.symmetric(horizontal: 22),
      decoration: BoxDecoration(
        color: colors.surfaceInput,
        borderRadius: BorderRadius.circular(SonoraRadii.pill),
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
      child: Row(
        spacing: 10,
        children: [
          if (widget.leading != null) widget.leading!,
          Expanded(
            child: TextField(
              controller: widget.controller,
              focusNode: _focus,
              obscureText: _obscured,
              keyboardType: widget.keyboardType,
              onSubmitted: widget.onSubmitted,
              cursorColor: colors.moss,
              style: SonoraText.body.copyWith(color: colors.ink),
              decoration: InputDecoration(
                isCollapsed: true,
                border: InputBorder.none,
                hintText: widget.placeholder,
                hintStyle: SonoraText.body.copyWith(color: colors.placeholder),
              ),
            ),
          ),
          if (widget.password)
            GestureDetector(
              onTap: () => setState(() => _obscured = !_obscured),
              child: SizedBox(
                width: 32,
                height: 32,
                child: Center(
                  child: SonoraIcon(
                    SonoraGlyph.eye,
                    size: 22,
                    color: colors.moss,
                  ),
                ),
              ),
            ),
        ],
      ),
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      spacing: 8,
      children: [
        Text(
          widget.label,
          style: SonoraText.body.copyWith(
            letterSpacing: 0.4,
            color: colors.ink,
          ),
        ),
        ErrorShake(error: error, child: control),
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
