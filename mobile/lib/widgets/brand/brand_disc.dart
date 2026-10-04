import 'package:flutter/material.dart';

/// The brand record artwork; turns once per [spin], or stays still when null.
class BrandDisc extends StatefulWidget {
  /// The original art, with its highlight.
  const BrandDisc.original({
    this.size = 26,
    this.spin = const Duration(seconds: 30),
    super.key,
  }) : asset = 'assets/artwork/brand_disc.png';

  /// The highlight-free art, so a spinning disc shows no fixed glare.
  const BrandDisc.plain({
    this.size = 26,
    this.spin = const Duration(seconds: 30),
    super.key,
  }) : asset = 'assets/artwork/brand_disc_plain.png';

  final String asset;
  final double size;
  final Duration? spin;

  @override
  State<BrandDisc> createState() => _BrandDiscState();
}

class _BrandDiscState extends State<BrandDisc>
    with SingleTickerProviderStateMixin {
  late final AnimationController? _controller = widget.spin == null
      ? null
      : AnimationController(vsync: this, duration: widget.spin);

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final controller = _controller;
    if (controller == null) return;
    if (MediaQuery.disableAnimationsOf(context)) {
      controller.stop();
    } else if (!controller.isAnimating) {
      controller.repeat();
    }
  }

  @override
  void dispose() {
    _controller?.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final disc = Image.asset(
      widget.asset,
      width: widget.size,
      height: widget.size,
      filterQuality: FilterQuality.high,
    );
    final controller = _controller;
    return RepaintBoundary(
      child: controller == null
          ? disc
          : RotationTransition(turns: controller, child: disc),
    );
  }
}
