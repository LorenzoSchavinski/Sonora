import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../icons/icons.dart';

class PrimaryButton extends StatefulWidget {
  const PrimaryButton({
    required this.label,
    required this.onPressed,
    this.leadingGlyph,
    this.trailingArrow = false,
    this.small = false,
    this.sheet = false,
    this.busy = false,
    super.key,
  });

  final String label;
  final VoidCallback? onPressed;
  final SonoraGlyph? leadingGlyph;
  final bool trailingArrow;

  /// Request in flight: the label becomes a spinner and taps are ignored.
  final bool busy;

  /// 42 high and only as wide as its label, for card actions.
  final bool small;

  /// 50 high, full width, for sheet footers.
  final bool sheet;

  @override
  State<PrimaryButton> createState() => _PrimaryButtonState();
}

class _PrimaryButtonState extends State<PrimaryButton> {
  bool _pressed = false;

  void _setPressed(bool value) => setState(() => _pressed = value);

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final small = widget.small;
    return Semantics(
      button: true,
      child: GestureDetector(
        onTapDown: (_) => _setPressed(true),
        onTapUp: (_) => _setPressed(false),
        onTapCancel: () => _setPressed(false),
        onTap: widget.busy ? null : widget.onPressed,
        child: Opacity(
          opacity: widget.onPressed == null ? 0.5 : 1,
          child: AnimatedScale(
            scale: _pressed ? 0.985 : 1,
            duration: const Duration(milliseconds: 180),
            curve: SonoraCurves.easeOut,
            child: Container(
              height: small ? 42 : (widget.sheet ? 50 : 58),
              width: small ? null : double.infinity,
              padding: small
                  ? const EdgeInsets.symmetric(horizontal: 20)
                  : null,
              decoration: BoxDecoration(
                color: colors.moss,
                borderRadius: BorderRadius.circular(SonoraRadii.pill),
              ),
              child: Stack(
                alignment: Alignment.center,
                children: [
                  if (widget.busy)
                    SizedBox.square(
                      dimension: 16,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        color: colors.onMoss,
                      ),
                    )
                  else
                    Row(
                      mainAxisSize: MainAxisSize.min,
                      spacing: 12,
                      children: [
                        if (widget.leadingGlyph != null)
                          SonoraIcon(
                            widget.leadingGlyph!,
                            size: 22,
                            color: colors.onMoss,
                          ),
                        Flexible(
                          child: Text(
                            widget.label,
                            overflow: TextOverflow.ellipsis,
                            style: _labelStyle(colors),
                          ),
                        ),
                      ],
                    ),
                  if (widget.trailingArrow && !widget.busy)
                    Positioned(
                      right: 26,
                      child: SonoraIcon(
                        SonoraGlyph.arrow,
                        size: 22,
                        color: colors.onMoss,
                      ),
                    ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  TextStyle _labelStyle(SonoraColors colors) => SonoraText.button.copyWith(
    fontSize: widget.small ? 15 : (widget.sheet ? 17 : 19),
    color: colors.onMoss,
  );
}
