import 'package:flutter/material.dart';

import '../../../app/input_limits.dart';
import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/icons/icons.dart';

class Composer extends StatefulWidget {
  const Composer({
    required this.placeholder,
    required this.blocked,
    required this.onSend,
    super.key,
  });

  final String placeholder;

  /// A send in flight, a pending suggestion or a running rewrite dims the pill and locks the field.
  final bool blocked;
  final ValueChanged<String> onSend;

  @override
  State<Composer> createState() => _ComposerState();
}

class _ComposerState extends State<Composer> {
  final TextEditingController _controller = TextEditingController();

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  void _send() {
    final text = _controller.text.trim();
    if (text.isEmpty || widget.blocked) return;
    _controller.clear();
    widget.onSend(text);
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Opacity(
      opacity: widget.blocked ? 0.6 : 1,
      child: Container(
        height: 62,
        padding: const EdgeInsets.only(left: 24, right: 8),
        decoration: BoxDecoration(
          color: colors.surfaceInput,
          border: Border.all(color: colors.controlBorder),
          borderRadius: BorderRadius.circular(SonoraRadii.pill),
        ),
        child: Row(
          spacing: 8,
          children: [
            Expanded(
              child: TextField(
                controller: _controller,
                maxLength: chatMessageMaxLength,
                enabled: !widget.blocked,
                cursorColor: colors.moss,
                textInputAction: TextInputAction.send,
                onSubmitted: (_) => _send(),
                style: SonoraText.body.copyWith(color: colors.ink),
                decoration: InputDecoration(
                  isCollapsed: true,
                  border: InputBorder.none,
                  counterText: '',
                  hintText: widget.placeholder,
                  hintStyle: SonoraText.body.copyWith(
                    color: colors.placeholder,
                  ),
                ),
              ),
            ),
            Semantics(
              button: true,
              label: AppText.of(context).sendLabel,
              child: GestureDetector(
                onTap: _send,
                child: Container(
                  width: 46,
                  height: 46,
                  decoration: BoxDecoration(
                    color: widget.blocked ? colors.controlBorder : colors.moss,
                    shape: BoxShape.circle,
                  ),
                  child: Center(
                    child: SonoraIcon(
                      SonoraGlyph.send,
                      size: 22,
                      color: colors.onMoss,
                    ),
                  ),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
