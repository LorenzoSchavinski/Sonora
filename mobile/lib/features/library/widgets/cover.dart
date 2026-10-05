import 'package:cached_network_image/cached_network_image.dart';
import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';
import '../../../widgets/icons/icons.dart';

/// A track's cover filling its box; a missing or broken image shows a note.
class Cover extends StatelessWidget {
  const Cover({required this.url, required this.radius, super.key});

  final String? url;
  final double radius;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final path = url;
    final placeholder = Center(
      child: SonoraIcon(SonoraGlyph.noteSingle, size: 28, color: colors.text3),
    );
    return ClipRRect(
      borderRadius: BorderRadius.circular(radius),
      child: ColoredBox(
        color: colors.surfacePanel,
        child: path == null
            ? placeholder
            : LayoutBuilder(
                builder: (context, constraints) => CachedNetworkImage(
                  imageUrl: path,
                  fit: BoxFit.cover,
                  memCacheWidth:
                      (constraints.maxWidth *
                              MediaQuery.devicePixelRatioOf(context))
                          .round(),
                  errorWidget: (_, _, _) => placeholder,
                ),
              ),
      ),
    );
  }
}
