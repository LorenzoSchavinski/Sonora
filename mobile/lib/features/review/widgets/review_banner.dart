import 'package:flutter/material.dart';

import '../../../app/theme/tokens.dart';

/// Record artwork strip above the review panel, cropped past its edges.
class ReviewBanner extends StatelessWidget {
  const ReviewBanner({super.key});

  @override
  Widget build(BuildContext context) {
    final width = MediaQuery.sizeOf(context).width;
    final dpr = MediaQuery.devicePixelRatioOf(context);
    return ClipRRect(
      borderRadius: BorderRadius.circular(16),
      child: SizedBox(
        height: 156,
        width: double.infinity,
        child: ColoredBox(
          color: context.colors.vinylBg,
          child: Transform.scale(
            scaleX: 1.04,
            scaleY: 1.16,
            child: Image.asset(
              'assets/artwork/review_vinyl.png',
              fit: BoxFit.cover,
              cacheWidth: (width * dpr).round(),
              cacheHeight: (156 * dpr).round(),
            ),
          ),
        ),
      ),
    );
  }
}
