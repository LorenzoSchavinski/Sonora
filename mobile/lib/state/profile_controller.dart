import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../api/api_error.dart';
import '../api/models/profile.dart';
import '../api/models/proposal.dart';
import '../api/models/rewrite.dart';
import '../api/sonora_api.dart';
import 'api_provider.dart';
import 'login_generation_provider.dart';

/// The surface whose write triggered a rewrite.
enum RewriteOrigin { chat, library, edit }

sealed class ProfileEvent {
  const ProfileEvent(this.origin);

  final RewriteOrigin origin;
}

final class ProfileRewriteStarted extends ProfileEvent {
  const ProfileRewriteStarted(super.origin);
}

final class ProfileRewriteDone extends ProfileEvent {
  const ProfileRewriteDone(super.origin, this.version);

  final int version;
}

/// The profile plus whatever currently blocks the composer.
class ProfileState {
  const ProfileState({
    this.profile,
    this.pendingProposal,
    this.rewriting = false,
    this.unreviewed = false,
    this.savingCatalog = false,
  });

  final Profile? profile;
  final Proposal? pendingProposal;
  final bool rewriting;

  /// True from a generation's success until review hands the profile to chat.
  final bool unreviewed;

  /// True while a catalog save is in flight; overlapping saves could end on the wrong catalog.
  final bool savingCatalog;

  bool get blocked => pendingProposal != null || rewriting;

  /// Carries the pending proposal through; clearing it needs a fresh state.
  ProfileState copyWith({
    Profile? profile,
    bool? rewriting,
    bool? unreviewed,
    bool? savingCatalog,
  }) => ProfileState(
    profile: profile ?? this.profile,
    pendingProposal: pendingProposal,
    rewriting: rewriting ?? this.rewriting,
    unreviewed: unreviewed ?? this.unreviewed,
    savingCatalog: savingCatalog ?? this.savingCatalog,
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

  /// The session the current rewrite generation began in.
  int? _rewriteSession;

  /// Bumped by every profile install, so a reload that overlapped one fetches again.
  int _profileUpdate = 0;

  /// Bumped by every fetch start; only the latest fetch may install.
  int _fetch = 0;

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
    _fetch++;
    state = const AsyncValue.loading();
    final next = await AsyncValue.guard(() async => _loaded(await _api.me()));
    if (session != _session) return;
    state = next;
  }

  /// A proposal left unresolved blocks the composer from the first load on.
  ProfileState _loaded(MeResult me) =>
      ProfileState(profile: me.profile, pendingProposal: me.pendingProposal);

  /// Takes a freshly generated profile, held unreviewed until review hands it to chat.
  void setGenerated(Profile? profile) {
    _profileUpdate++;
    state = AsyncValue.data(ProfileState(profile: profile, unreviewed: true));
  }

  Future<void> saveDisplayText(String displayText) async {
    final session = _session;
    final result = await _api.editProfile(displayText: displayText);
    if (session != _session) return;
    _setProfile(result.profile);
    applyRewrite(result.rewrite, RewriteOrigin.edit);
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
      applyRewrite(result.rewrite, RewriteOrigin.edit);
    } on ApiError catch (error) {
      if (error.code == 'version_conflict') await load();
      rethrow;
    }
  }

  /// Changes only the catalog field, so a rewrite reload that lands while the
  /// save is in flight keeps its newer text and lists.
  Future<void> setCatalog(String catalog) async {
    if (_current.savingCatalog) return;
    final previous = _current.profile!.preferredCatalog;
    if (previous == catalog) return;
    // The tile flips before the api answers.
    _setProfile(_current.profile!.copyWith(preferredCatalog: catalog));
    state = AsyncValue.data(_current.copyWith(savingCatalog: true));
    final session = _session;
    try {
      final saved = (await _api.editProfile(preferredCatalog: catalog)).profile;
      if (session != _session) return;
      final current = _current.profile!;
      _setProfile(
        saved.version > current.version
            ? saved
            : current.copyWith(preferredCatalog: saved.preferredCatalog),
      );
    } on ApiError {
      if (session != _session) return;
      final current = _current.profile!;
      if (current.preferredCatalog != catalog) return;
      _setProfile(current.copyWith(preferredCatalog: previous));
    } finally {
      // A new session's state is already fresh; clearing it would unlock its own save.
      if (session == _session) {
        state = AsyncValue.data(_current.copyWith(savingCatalog: false));
      }
    }
  }

  /// Installs the profile the language save answers with, so the card text and version stay current.
  Future<void> setLanguage(String wireCode) async {
    final session = _session;
    final saved = (await _api.editProfile(language: wireCode)).profile;
    if (session != _session) return;
    final current = _current.profile;
    if (current == null || saved.version > current.version) _setProfile(saved);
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
        savingCatalog: current.savingCatalog,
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
    if (result.accepted && !result.rewrite.rewritten) unawaited(_reload());
    // Proposals are only resolved from the chat.
    applyRewrite(result.rewrite, RewriteOrigin.chat);
    return result;
  }

  /// Reloads the full profile after [rewriteDelay], which the chat animates
  /// against; the rewrite fields lack the taste lists, so they are never applied alone.
  void applyRewrite(RewriteFields rewrite, RewriteOrigin origin) {
    if (!rewrite.rewritten) return;
    final generation = beginRewrite(origin);
    unawaited(
      Future<void>.delayed(
        rewriteDelay,
      ).then((_) => finishRewrite(generation, origin, rewritten: true)),
    );
  }

  /// Raises the rewrite card; the returned generation is [finishRewrite]'s key.
  int beginRewrite(RewriteOrigin origin) {
    final generation = ++_rewriteGeneration;
    _rewriteSession = _session;
    _setRewriting(true);
    _events.add(ProfileRewriteStarted(origin));
    return generation;
  }

  /// Lowers the card [beginRewrite] raised, after reloading when the write
  /// [rewritten] the profile; a newer rewrite owns the card instead.
  Future<void> finishRewrite(
    int generation,
    RewriteOrigin origin, {
    required bool rewritten,
  }) async {
    if (!_ownsRewrite(generation)) return;
    try {
      if (rewritten) await _reload();
    } on ApiError {
      // Reload failed: the composer must still unblock, on the old profile.
    } finally {
      // A newer rewrite or another session may have taken the card during the reload.
      if (_ownsRewrite(generation)) {
        _setRewriting(false);
        if (rewritten) {
          _events.add(
            ProfileRewriteDone(origin, _current.profile?.version ?? 0),
          );
        }
      }
    }
  }

  bool _ownsRewrite(int generation) =>
      !_disposed &&
      generation == _rewriteGeneration &&
      _rewriteSession == _session;

  void _setRewriting(bool rewriting) {
    // An AsyncError (e.g. a failed me() after logout) must stay visible, not
    // get papered over with an empty data state.
    if (!state.hasValue) return;
    state = AsyncValue.data(_current.copyWith(rewriting: rewriting));
  }

  void _setProfile(Profile profile) {
    _profileUpdate++;
    state = AsyncValue.data(_current.copyWith(profile: profile));
  }

  /// An install during the fetch (a rollback, an older save answer) may be
  /// behind the server, so the reload fetches again rather than dropping out.
  Future<void> _reload() async {
    final session = _session;
    final fetch = ++_fetch;
    final update = _profileUpdate;
    final fresh = (await _api.me()).profile;
    if (_disposed || session != _session || fetch != _fetch) return;
    if (update != _profileUpdate) return _reload();
    if (fresh == null) return;
    _setProfile(fresh);
  }
}
