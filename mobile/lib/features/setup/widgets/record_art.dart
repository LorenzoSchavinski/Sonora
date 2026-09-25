import 'package:flutter/material.dart';

/// The setup record artwork, decoded at the width it is laid out in.
class RecordArt extends StatelessWidget {
  const RecordArt({required this.width, super.key});

  final double width;

  @override
  Widget build(BuildContext context) {
    return Image.asset(
      'assets/artwork/setup_record.png',
      fit: BoxFit.contain,
      cacheWidth: (width * MediaQuery.devicePixelRatioOf(context)).round(),
    );
  }
}
