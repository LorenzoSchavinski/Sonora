import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/auth_controller.dart';
import '../../state/generation_controller.dart';
import '../../state/profile_controller.dart';
import '../../widgets/brand/brand_disc.dart';
import '../../widgets/brand/wordmark.dart';

/// Seconds the intro animation runs; every part is placed inside it.
const double _introSeconds = 1.9;

/// The disc spins up while the session resolves, then hands off to the right start.
class SplashScreen extends ConsumerStatefulWidget {
  const SplashScreen({super.key});

  @override
  ConsumerState<SplashScreen> createState() => _SplashScreenState();
}

class _SplashScreenState extends ConsumerState<SplashScreen>
    with SingleTickerProviderStateMixin {
  static const Duration _hold = Duration(milliseconds: 2600);

  final Completer<void> _skipped = Completer<void>();
  Timer? _holdTimer;
  late final AnimationController _controller = AnimationController(
    vsync: this,
    duration: Duration(milliseconds: (_introSeconds * 1000).round()),
  );

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => unawaited(_run()));
  }

  @override
  void dispose() {
    _holdTimer?.cancel();
    _controller.dispose();
    super.dispose();
  }

  Future<void> _run() async {
    final animate = !MediaQuery.disableAnimationsOf(context);
    if (animate) _controller.forward();
    // Warm both screens reachable right after splash, not just welcome's.
    for (final asset in const [
      'assets/artwork/welcome_collage.png',
      'assets/artwork/setup_record.png',
    ]) {
      unawaited(precacheImage(AssetImage(asset), context));
    }
    final load = _resolve();
    // Skip races the hold: a skip tap navigates on whatever session and profile
    // state is known now, and the resolve keeps running either way.
    final hold = animate ? Future.wait([load, _holdFuture()]) : load;
    await Future.any([_skipped.future, hold]);
    if (!mounted) return;
    if (ref.read(authProvider).value?.signedIn != true) {
      context.go('/welcome');
      return;
    }
    final profile = ref.read(profileProvider);
    // Only a resolved null profile means "no profile": still loading or
    // errored isn't established yet, and chat tolerates either.
    if (!profile.hasValue || profile.value?.profile != null) {
      context.go('/chat');
      return;
    }
    // A generation left running by the last run is picked up, not restarted.
    final resumed = await ref.read(generationProvider.notifier).resume();
    if (!mounted) return;
    context.go(resumed ? '/generating' : '/setup');
  }

  /// A cancelable stand-in for `Future.delayed(_hold)`, so a torn-down splash
  /// never leaves a real timer pending behind it.
  Future<void> _holdFuture() {
    final completer = Completer<void>();
    _holdTimer = Timer(_hold, completer.complete);
    return completer.future;
  }

  /// The stored session first: the profile only means something under one.
  Future<void> _resolve() async {
    final auth = await ref.read(authProvider.future);
    if (auth.signedIn) await ref.read(profileProvider.notifier).load();
  }

  void _skip() {
    if (!_skipped.isCompleted) _skipped.complete();
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    return Scaffold(
      body: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: _skip,
        child: Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              _DiscIn(
                animation: _controller,
                child: const BrandDisc(size: 150, spin: Duration(seconds: 6)),
              ),
              const SizedBox(height: 28),
              _Rise(
                animation: _controller,
                start: 0.8,
                child: const Wordmark(),
              ),
              const SizedBox(height: 6),
              _Rise(
                animation: _controller,
                start: 1.2,
                child: Text(
                  AppText.of(context).tagline,
                  style: SonoraText.tiny.copyWith(
                    letterSpacing: 0.3,
                    color: colors.text2,
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// The disc drops in: scaled down and turned back, settling over 1.1 s.
class _DiscIn extends StatelessWidget {
  const _DiscIn({required this.animation, required this.child});

  static const Interval _entry = Interval(
    0,
    1.1 / _introSeconds,
    curve: SonoraCurves.easeOut,
  );

  final Animation<double> animation;
  final Widget child;

  @override
  Widget build(BuildContext context) {
    if (MediaQuery.disableAnimationsOf(context)) return child;
    return AnimatedBuilder(
      animation: animation,
      builder: (context, child) {
        final t = _entry.transform(animation.value);
        return Opacity(
          opacity: math.min(t / 0.6, 1.0),
          child: Transform.rotate(
            angle: -120 * math.pi / 180 * (1 - t),
            child: Transform.scale(scale: 0.6 + 0.4 * t, child: child),
          ),
        );
      },
      child: child,
    );
  }
}

/// Fade and 14 px rise, held back until [start] seconds into the intro.
class _Rise extends StatelessWidget {
  const _Rise({
    required this.animation,
    required this.start,
    required this.child,
  });

  final Animation<double> animation;
  final double start;
  final Widget child;

  @override
  Widget build(BuildContext context) {
    if (MediaQuery.disableAnimationsOf(context)) return child;
    final entry = Interval(
      start / _introSeconds,
      (start + 0.7) / _introSeconds,
      curve: SonoraCurves.easeOut,
    );
    return AnimatedBuilder(
      animation: animation,
      builder: (context, child) {
        final t = entry.transform(animation.value);
        return Opacity(
          opacity: t,
          child: Transform.translate(
            offset: Offset(0, 14 * (1 - t)),
            child: child,
          ),
        );
      },
      child: child,
    );
  }
}
