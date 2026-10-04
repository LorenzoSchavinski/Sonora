import 'package:flutter/material.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';

class Wordmark extends StatelessWidget {
  const Wordmark({this.small = false, super.key});

  final bool small;

  @override
  Widget build(BuildContext context) {
    final style = small ? SonoraText.wordmarkSmall : SonoraText.wordmark;
    return Text('sonora', style: style.copyWith(color: context.colors.ink));
  }
}
