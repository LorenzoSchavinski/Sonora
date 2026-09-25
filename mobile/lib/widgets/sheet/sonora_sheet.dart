import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';

/// Bottom sheet for pickers and forms; sizes to content up to 70% of the
/// screen, scrolls past that, and lifts above the keyboard.
Future<T?> showSonoraSheet<T>(
  BuildContext context, {
  required String title,
  required String lead,
  required Widget body,
  Widget? aside,
}) {
  return showModalBottomSheet<T>(
    context: context,
    isScrollControlled: true,
    backgroundColor: Colors.transparent,
    barrierColor: const Color.fromRGBO(8, 12, 17, 0.38),
    sheetAnimationStyle: AnimationStyle(
      duration: const Duration(milliseconds: 420),
      curve: SonoraCurves.easeOut,
    ),
    builder: (context) =>
        _Sheet(title: title, lead: lead, aside: aside, body: body),
  );
}

class _Sheet extends StatelessWidget {
  const _Sheet({
    required this.title,
    required this.lead,
    required this.body,
    this.aside,
  });

  final String title;
  final String lead;
  final Widget body;
  final Widget? aside;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final media = MediaQuery.of(context);
    return Padding(
      padding: EdgeInsets.only(bottom: media.viewInsets.bottom),
      child: ConstrainedBox(
        constraints: BoxConstraints(maxHeight: media.size.height * 0.7),
        child: Container(
          decoration: BoxDecoration(
            color: colors.surfaceInput,
            borderRadius: const BorderRadius.vertical(top: Radius.circular(26)),
            boxShadow: const [
              BoxShadow(
                color: Color.fromRGBO(8, 12, 17, 0.12),
                blurRadius: 30,
                offset: Offset(0, -8),
              ),
            ],
          ),
          padding: EdgeInsets.fromLTRB(
            22,
            10,
            22,
            media.padding.bottom > 0 ? 16 + media.padding.bottom : 24,
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Center(
                child: Container(
                  width: 40,
                  height: 4,
                  margin: const EdgeInsets.only(bottom: 18),
                  decoration: BoxDecoration(
                    color: colors.divider,
                    borderRadius: BorderRadius.circular(2),
                  ),
                ),
              ),
              Row(
                spacing: 12,
                children: [
                  Expanded(
                    child: Text(
                      title,
                      style: SonoraText.sectionHeadline.copyWith(
                        fontSize: 24,
                        color: colors.ink,
                      ),
                    ),
                  ),
                  ?aside,
                ],
              ),
              const SizedBox(height: 4),
              Text(
                lead,
                style: SonoraText.body.copyWith(
                  fontSize: 15,
                  color: colors.text2,
                ),
              ),
              const SizedBox(height: 14),
              Flexible(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.only(top: 4, bottom: 12),
                  child: body,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
