import 'package:flutter/material.dart';

/// Canvas-colored placeholder shown while a route waits on its data.
class ScreenLoading extends StatelessWidget {
  const ScreenLoading({super.key});

  @override
  Widget build(BuildContext context) => const Scaffold(body: SizedBox.shrink());
}
