import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../api/api_error.dart';
import '../api/models/profile.dart';
import '../api/models/proposal.dart';
import '../api/models/rewrite.dart';
import '../api/sonora_api.dart';
import 'api_provider.dart';
import 'login_generation_provider.dart';

sealed class ProfileEvent {
  const ProfileEvent();
}

final class ProfileRewriteStarted extends ProfileEvent {
  const ProfileRewriteStarted();
}

final class ProfileRewriteDone extends ProfileEvent {
  const ProfileRewriteDone(this.version);

  final int version;
}

/// The profile plus whatever currently blocks the composer.
class ProfileState {
  const ProfileState({
    this.profile,
    this.pendingProposal,
    this.rewriting = false,
    this.unreviewed = false,
  });

  final Profile? profile;
  final Proposal? pendingProposal;
  final bool rewriting;

  /// True from a generation's success until review hands the profile to chat.
  final bool unreviewed;

  bool get blocked => pendingProposal != null || rewriting;

  /// Carries the pending proposal through; clearing it needs a fresh state.
  ProfileState copyWith({Profile? profile, bool? rewriting, bool? unreviewed}) =>
      ProfileState(
        profile: profile ?? this.profile,
        pendingProposal: pendingProposal,
        rewriting: rewriting ?? this.rewriting,
        unreviewed: unreviewed ?? this.unreviewed,
      );
}

final profileProvider = AsyncNotifierProvider<ProfileController, ProfileState>(
  ProfileController.new,
);

class ProfileController extends AsyncNotifier<ProfileState> {
  ProfileController({this.rewriteDelay = const Duration(seconds: 7)});

  /// How long the rewrite card stays up before the new text lands.
  final Duration rewriteDelay;

  late StreamController<ProfileEvent> _events;

  /// Bumped on every rewrite so an older delayed reveal can't overwrite a newer one.
  int _rewriteGeneration = 0;

  late bool _disposed;

  Stream<ProfileEvent> get events => _events.stream;

  SonoraApi get _api => ref.read(apiProvider);

  /// Captured before an api call: a sign in or out lands a new one, and the
  /// answer to the old session is then dropped.
  int get _session => ref.read(loginGenerationProvider);

  ProfileState get _current => state.value ?? const ProfileState();

  @override
  Future<ProfileState> build() async {
    // Each sign in and out rebuilds on this same instance: everything is reset
    // here, and the bump strands a reveal the prior build left pending.
    ref.watch(loginGenerationProvider);
    _events = StreamController<ProfileEvent>.broadcast();
    _disposed = false;
    _rewriteGeneration++;
    ref.onDispose(() {
      _disposed = true;
      unawaited(_events.close());
    });
    return _loaded(await _api.me());
  }

  Future<void> load() async {
    final session = _session;
    state = const AsyncValue.loading();
    final next = await AsyncValue.guard(() async => _loaded(await _api.me()));
    if (session != _session) return;
    state = next;
  }

  /// A proposal left unresolved blocks the composer from the first load on.
  ProfileState _loaded(MeResult me) =>
      ProfileState(profile: me.profile, pendingProposal: me.pendingProposal);

  /// Takes a freshly generated profile, held unreviewed until review hands it to chat.
  void setGenerated(Profile? profile) =>
      state = AsyncValue.data(ProfileState(profile: profile, unreviewed: true));

  Future<void> saveDisplayText(String displayText) async {
    final session = _session;
    final result = await _api.editProfile(displayText: displayText);
    if (session != _session) return;
    _setProfile(result.profile);
    applyRewrite(result.rewrite);
  }

  /// Sends the taste lists against the loaded version; a conflict reloads the
  /// profile before the caller renders the error.
  Future<void> saveTasteFeatures(TasteFeatures features) async {
    final profile = _current.profile!;
    final session = _session;
    try {
      final result = await _api.editProfile(
        genres: features.genres,
        instruments: features.instruments,
        artistsCore: features.artistsCore,
        avoid: features.avoid,
        expectedVersion: profile.version,
      );
      if (session != _session) return;
      _setProfile(result.profile);
      applyRewrite(result.rewrite);
    } on ApiError catch (error) {
      if (error.code == 'version_conflict') await load();
      rethrow;
    }
  }

  Future<void> setCatalog(String catalog) async {
    final previous = _current.profile!;
    if (previous.preferredCatalog == catalog) return;
    // The tile flips before the api answers.
    _setProfile(previous.copyWith(preferredCatalog: catalog));
    final session = _session;
    try {
      final result = await _api.editProfile(preferredCatalog: catalog);
      if (session != _session) return;
      _setProfile(result.profile);
    } on ApiError {
      if (session != _session) return;
      _setProfile(previous);
    }
  }

  void setPendingProposal(Proposal? proposal) {
    final current = _current;
    // Rebuilt rather than copied: a null proposal has to clear it.
    state = AsyncValue.data(
      ProfileState(
        profile: current.profile,
        pendingProposal: proposal,
        rewriting: current.rewriting,
        unreviewed: current.unreviewed,
      ),
    );
  }

  void markReviewed() =>
      state = AsyncValue.data(_current.copyWith(unreviewed: false));

  Future<ConfirmResult> confirm(
    Proposal proposal, {
    required bool accept,
    EditedValues? edited,
  }) async {
    final session = _session;
    final result = await _api.confirm(
      proposal.id,
      accept: accept,
      edited: edited,
    );
    if (session != _session) return result;
    setPendingProposal(null);
    // Confirm carries display_text/version but not taste_features, so an
    // accepted proposal needs a full profile reload to stay in sync.
    applyRewrite(result.rewrite, refreshProfile: result.accepted);
    return result;
  }

  /// Applies the rewrite block an endpoint returned. A full rewrite reveals
  /// after [rewriteDelay], which the chat animates against.
  void applyRewrite(RewriteFields rewrite, {bool refreshProfile = false}) {
    if (!rewrite.rewritten) {
      unawaited(_apply(rewrite, refreshProfile));
      return;
    }
    final generation = ++_rewriteGeneration;
    _setRewriting(true);
    _events.add(const ProfileRewriteStarted());
    unawaited(
      Future<void>.delayed(rewriteDelay).then((_) async {
        if (_disposed || generation != _rewriteGeneration) return;
        try {
          await _apply(rewrite, refreshProfile);
        } on ApiError {
          // Reload failed: the composer must still unblock, on the old profile.
        } finally {
          if (!_disposed) {
            _setRewriting(false);
            _events.add(ProfileRewriteDone(_current.profile?.version ?? 0));
          }
        }
      }),
    );
  }

  void _setRewriting(bool rewriting) {
    // An AsyncError (e.g. a failed me() after logout) must stay visible, not
    // get papered over with an empty data state.
    if (!state.hasValue) return;
    state = AsyncValue.data(_current.copyWith(rewriting: rewriting));
  }

  void _setProfile(Profile profile) =>
      state = AsyncValue.data(_current.copyWith(profile: profile));

  Future<void> _apply(RewriteFields rewrite, bool refreshProfile) async {
    if (refreshProfile) {
      final session = _session;
      final fresh = (await _api.me()).profile;
      if (_disposed || fresh == null || session != _session) return;
      _setProfile(fresh);
      return;
    }
    if (_disposed) return;
    _applyText(rewrite);
  }

  void _applyText(RewriteFields rewrite) {
    final profile = _current.profile;
    if (profile == null) return;
    if (rewrite.displayText == null && rewrite.profileVersion == null) return;
    // A later save may already have moved the version past this delayed reveal.
    final version = rewrite.profileVersion == null
        ? null
        : rewrite.profileVersion! > profile.version
        ? rewrite.profileVersion
        : profile.version;
    _setProfile(
      profile.copyWith(displayText: rewrite.displayText, version: version),
    );
  }
}
