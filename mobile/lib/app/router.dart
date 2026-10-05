import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../features/chat/chat_screen.dart';
import '../features/library/library_screen.dart';
import '../features/library/track_screen.dart';
import '../features/login/login_screen.dart';
import '../features/profile/detail_screen.dart';
import '../features/profile/overview_screen.dart';
import '../features/review/review_screen.dart';
import '../features/setup/generating_screen.dart';
import '../features/setup/setup_screen.dart';
import '../features/splash/splash_screen.dart';
import '../features/welcome/welcome_screen.dart';
import '../state/auth_controller.dart';
import '../state/profile_controller.dart';
import '../widgets/motion/screen_transition.dart';

/// Flow order: moving to an earlier screen plays the transition backwards.
const List<String> _order = [
  '/splash',
  '/welcome',
  '/login',
  '/setup',
  '/generating',
  '/review',
  '/library',
  '/library/track',
  '/chat',
  '/profile',
  '/profile/detail',
];

/// Reachable without a session.
const Set<String> _public = {'/splash', '/welcome', '/login'};

/// Reachable only once a profile exists.
const Set<String> _needsProfile = {
  '/library',
  '/library/track',
  '/chat',
  '/profile',
  '/profile/detail',
};

final routerProvider = Provider<GoRouter>((ref) {
  // go_router rebuilds the stack bottom up, so the last index seen is the
  // screen being left.
  var previous = 0;
  Page<void> page(GoRouterState state, Widget child) {
    final index = _order.indexOf(state.uri.path);
    final back = index < previous;
    previous = index;
    return sonoraPage(key: state.pageKey, back: back, child: child);
  }

  final refresh = _SessionRefresh(ref);
  ref.onDispose(refresh.dispose);

  late final GoRouter router;
  // A pushed route never shows in the redirect's location, which stays at
  // the route it was pushed over; only the delegate's stack holds it.
  bool generatingPushed() => router.routerDelegate.currentConfiguration.matches
      .any((match) => match.matchedLocation == '/generating');

  router = GoRouter(
    initialLocation: '/splash',
    refreshListenable: refresh,
    redirect: (context, state) =>
        _redirect(ref, state.uri.path, generatingPushed: generatingPushed()),
    routes: [
      GoRoute(
        path: '/splash',
        pageBuilder: (context, state) => page(state, const SplashScreen()),
      ),
      GoRoute(
        path: '/welcome',
        pageBuilder: (context, state) => page(state, const WelcomeScreen()),
      ),
      GoRoute(
        path: '/login',
        pageBuilder: (context, state) => page(state, const LoginScreen()),
      ),
      GoRoute(
        path: '/setup',
        pageBuilder: (context, state) => page(state, const SetupScreen()),
      ),
      GoRoute(
        path: '/generating',
        pageBuilder: (context, state) => page(state, const GeneratingScreen()),
      ),
      GoRoute(
        path: '/review',
        pageBuilder: (context, state) => page(state, const ReviewScreen()),
      ),
      GoRoute(
        path: '/library',
        pageBuilder: (context, state) => page(state, const LibraryScreen()),
        routes: [
          GoRoute(
            path: 'track',
            pageBuilder: (context, state) => page(
              state,
              TrackScreen(
                recommendationId: int.parse(state.uri.queryParameters['id']!),
              ),
            ),
          ),
        ],
      ),
      GoRoute(
        path: '/chat',
        pageBuilder: (context, state) => page(state, const ChatScreen()),
      ),
      GoRoute(
        path: '/profile',
        pageBuilder: (context, state) =>
            page(state, const ProfileOverviewScreen()),
        routes: [
          GoRoute(
            path: 'detail',
            pageBuilder: (context, state) =>
                page(state, const ProfileDetailScreen()),
          ),
        ],
      ),
    ],
  );
  return router;
});

/// Keeps the session out of the screens: a signed out visitor is sent to login
/// and a signed in one without a profile to setup.
String? _redirect(Ref ref, String location, {required bool generatingPushed}) {
  final auth = ref.read(authProvider).value;
  // The stored session is still being checked; splash is holding the screen.
  if (auth == null) return null;
  if (!auth.signedIn) return _public.contains(location) ? null : '/login';
  final profile = ref.read(profileProvider);
  // Still loading: a missing profile is not established yet.
  if (profile.isLoading) return null;
  // Failed on login: chat tolerates an errored profile, same as splash.
  if (profile.hasError) return location == '/login' ? '/chat' : null;
  if (profile.value?.profile == null) {
    return _needsProfile.contains(location) || location == '/login'
        ? '/setup'
        : null;
  }
  // /setup too: login's own redirect there was based on a profile still
  // loading at the time, and the resolved profile may say otherwise.
  if (location != '/login' && location != '/setup') return null;
  // A pushed /generating opens review itself once its steps finish.
  if (generatingPushed) return null;
  // A job finishing after a back out of /generating still gets its review.
  return profile.requireValue.unreviewed ? '/review' : '/chat';
}

/// Re-runs the redirect when the session or the profile changes.
class _SessionRefresh extends ChangeNotifier {
  _SessionRefresh(Ref ref) {
    ref.listen(authProvider, (_, _) => notifyListeners());
    ref.listen(profileProvider, (_, _) => notifyListeners());
  }
}
