import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../api/api_error.dart';
import '../api/models/chat_reply.dart';
import '../api/models/conversation.dart';
import '../api/models/proposal.dart';
import '../api/models/recommendation.dart';
import '../api/sonora_api.dart';
import 'api_provider.dart';
import 'chat_entry.dart';
import 'clock_provider.dart';
import 'login_generation_provider.dart';
import 'preview/player.dart';
import 'profile_controller.dart';

/// The open conversation and the transcript on screen.
class ChatState {
  const ChatState({
    this.conversationId,
    this.entries = const [],
    this.loadGeneration = 0,
  });

  /// Null until a conversation is created or opened.
  final int? conversationId;
  final List<ChatEntry> entries;

  /// Bumped on every open and new chat, so a slower load drops its result.
  final int loadGeneration;

  ChatState copyWith({int? conversationId, List<ChatEntry>? entries}) =>
      ChatState(
        conversationId: conversationId ?? this.conversationId,
        entries: entries ?? this.entries,
        loadGeneration: loadGeneration,
      );
}

final chatProvider = NotifierProvider<ChatController, ChatState>(
  ChatController.new,
);

/// Whether a `send` request is in flight, watchable so the composer can disable itself.
final chatSendingProvider = NotifierProvider<ChatSendingController, bool>(
  ChatSendingController.new,
);

class ChatSendingController extends Notifier<bool> {
  @override
  bool build() => false;

  void set(bool value) => state = value;
}

class ChatController extends Notifier<ChatState> {
  ChatController({this.cardGap = const Duration(milliseconds: 260)});

  /// Pause between recommendation cards as they land.
  final Duration cardGap;

  @override
  ChatState build() {
    // Per account: each sign in and out rebuilds the transcript.
    ref.watch(loginGenerationProvider);
    final subscription = _profile.events.listen(_onProfileEvent);
    ref.onDispose(subscription.cancel);
    unawaited(_openPendingProposal());
    return const ChatState();
  }

  /// A proposal still pending from an earlier session blocks the composer, so
  /// its conversation opens on startup to put the card back on screen.
  Future<void> _openPendingProposal() async {
    final ProfileState profile;
    try {
      profile = await ref.read(profileProvider.future);
    } on ApiError {
      // A failed /me already surfaces through the profile state itself.
      return;
    }
    final id = profile.pendingProposal?.conversationId;
    // A conversation opened or started meanwhile owns the transcript instead.
    if (id == null || state.conversationId != null) return;
    await _load(id, highlightPending: true);
  }

  ProfileController get _profile => ref.read(profileProvider.notifier);

  SonoraApi get _api => ref.read(apiProvider);

  /// Captured before an api call: a sign in or out lands a new one, and the
  /// transcript of the old session is then left alone.
  int get _session => ref.read(loginGenerationProvider);

  bool get blocked => ref.read(profileProvider).value?.blocked ?? false;

  Future<void> send(String text) async {
    // One request at a time: a second tap while sending is ignored outright,
    // and newConversation refuses while sending, so no in-flight turn can be orphaned.
    if (blocked || ref.read(chatSendingProvider)) return;
    // Marked before the first await: a second call made before this one
    // yields must see it and bail out at the guard above.
    ref.read(chatSendingProvider.notifier).set(true);
    final session = _session;
    _setEntries([
      ...state.entries,
      UserMessage(text, ref.read(clockProvider)()),
      TypingIndicator(),
    ]);
    try {
      final ChatReply reply;
      try {
        reply = await _api.recommend(text, await _openConversation());
      } on ApiError catch (error) {
        if (session != _session) return;
        final pending = error.pendingProposal;
        final pendingConversationId = pending?.conversationId;
        if (pending != null && pendingConversationId != null) {
          _profile.setPendingProposal(pending);
          // The unresolved proposal belongs to another conversation: send the
          // user there rather than copying its card into this one.
          await _load(pendingConversationId, highlightPending: true);
          return;
        }
        _setEntries([
          ..._withoutTyping,
          ErrorEntry(error.message, error.kind, text),
        ]);
        return;
      }
      if (session != _session) return;
      state = state.copyWith(
        conversationId: reply.conversationId,
        entries: [..._withoutTyping, AssistantMessage(reply.summary)],
      );
      for (final item in reply.items) {
        await Future<void>.delayed(cardGap);
        if (session != _session) return;
        _setEntries([...state.entries, RecommendationEntry(item: item)]);
      }
      final proposal = reply.proposal;
      if (proposal != null) {
        _profile.setPendingProposal(proposal);
        _setEntries([
          ...state.entries,
          ProposalEntry(proposal: proposal, summary: proposal.summary),
        ]);
      }
      _profile.applyRewrite(reply.rewrite);
    } finally {
      if (session == _session) {
        _setEntries(_withoutTyping.toList(growable: false));
      }
      ref.read(chatSendingProvider.notifier).set(false);
    }
  }

  /// The conversation to send into, created on the first turn of a new chat.
  Future<int> _openConversation() async {
    final open = state.conversationId;
    if (open != null) return open;
    final created = await _api.createConversation();
    state = state.copyWith(conversationId: created.id);
    return created.id;
  }

  /// Drops the error bubble and resends the turn that failed.
  Future<void> retry(ErrorEntry entry) {
    _setEntries([
      for (final current in state.entries)
        if (current.id != entry.id) current,
    ]);
    return send(entry.retryMessage);
  }

  /// An `unknown_terms` refusal of [edited] puts the entry back and rethrows,
  /// so the edit sheet can name the terms under their fields.
  Future<void> resolveProposal(
    ProposalEntry entry, {
    required bool accept,
    EditedValues? edited,
  }) async {
    if (entry.status != ProposalStatus.pending &&
        entry.status != ProposalStatus.failed) {
      return;
    }
    final session = _session;
    _replace(
      entry,
      entry.copyWith(status: ProposalStatus.confirming, edited: edited != null),
    );
    final ConfirmResult result;
    try {
      result = await _profile.confirm(
        entry.proposal,
        accept: accept,
        edited: edited,
      );
    } on ApiError catch (error) {
      if (session != _session) return;
      if (error.code == 'unknown_terms') {
        _replace(entry, entry);
        rethrow;
      }
      _replace(
        entry,
        entry.copyWith(
          status: ProposalStatus.failed,
          error: error.message,
          errorKind: error.kind,
        ),
      );
      return;
    }
    if (session != _session) return;
    final status = result.accepted
        ? ProposalStatus.accepted
        : ProposalStatus.rejected;
    _replace(entry, entry.copyWith(status: status, edited: edited != null));
    if (!result.accepted) return;
    final version =
        result.rewrite.profileVersion ??
        ref.read(profileProvider).value!.profile!.version;
    _setEntries([...state.entries, EventLine(ProfileChange.updated, version)]);
  }

  Future<void> setVerdict(
    RecommendationEntry entry,
    Sentiment sentiment,
  ) async {
    // The backend has no delete for feedback, so a repeat tap is a no-op, not a clear.
    if (entry.verdict == sentiment) return;
    // Shown at once; a failed call puts the untouched entry back.
    _replace(entry, entry.copyWith(verdict: sentiment));
    final session = _session;
    try {
      final rewrite = await _api.feedback(
        conversationId: state.conversationId!,
        source: entry.item.source,
        sourceId: entry.item.sourceId ?? entry.item.id,
        sentiment: sentiment,
      );
      if (session != _session) return;
      _profile.applyRewrite(rewrite);
    } on ApiError {
      if (session != _session) return;
      _replace(entry, entry);
    }
  }

  /// Empties the transcript and claims a conversation, idempotent; a
  /// pending proposal reopens its own chat instead.
  Future<void> newConversation() async {
    if (ref.read(chatSendingProvider)) return;
    unawaited(ref.read(previewPlayerProvider).stop());
    final pendingId = ref.read(profileProvider).value?.pendingProposal?.conversationId;
    if (pendingId != null) {
      await _load(pendingId, highlightPending: true);
      return;
    }
    final generation = state.loadGeneration + 1;
    state = ChatState(loadGeneration: generation);
    final session = _session;
    final ConversationSummary created;
    try {
      created = await _api.createConversation();
    } on ApiError {
      if (generation != state.loadGeneration || session != _session) {
        return;
      }
      _setEntries([TranscriptErrorEntry()]);
      return;
    }
    if (generation != state.loadGeneration || session != _session) return;
    state = state.copyWith(conversationId: created.id);
  }

  Future<void> openConversation(int id) async {
    if (ref.read(chatSendingProvider)) return;
    unawaited(ref.read(previewPlayerProvider).stop());
    await _load(id);
  }

  /// Replaces the transcript with a stored one; a newer open, new chat or sign
  /// in drops this load's result.
  Future<void> _load(int id, {bool highlightPending = false}) async {
    final generation = state.loadGeneration + 1;
    state = ChatState(conversationId: id, loadGeneration: generation);
    final session = _session;
    final ConversationTranscript transcript;
    try {
      transcript = await _api.getConversation(id);
    } on ApiError {
      if (generation != state.loadGeneration || session != _session) {
        return;
      }
      _setEntries([TranscriptErrorEntry()]);
      return;
    }
    if (generation != state.loadGeneration || session != _session) return;
    _setEntries(_entriesOf(transcript, highlightPending));
  }

  List<ChatEntry> _entriesOf(
    ConversationTranscript transcript,
    bool highlightPending,
  ) {
    final entries = <ChatEntry>[];
    for (final message in transcript.messages) {
      if (message.role == MessageRole.user) {
        entries.add(UserMessage(message.content, message.createdAt.toLocal()));
        continue;
      }
      entries.add(AssistantMessage(message.content));
      for (final card in message.recommendations) {
        entries.add(
          RecommendationEntry(item: card.recommendation, verdict: card.verdict),
        );
      }
      final stored = message.proposal;
      if (stored == null) continue;
      final status = ProposalStatus.values.byName(stored.status);
      entries.add(
        ProposalEntry(
          proposal: stored.proposal,
          summary: stored.proposal.summary,
          status: status,
          highlighted: highlightPending && status == ProposalStatus.pending,
        ),
      );
    }
    return entries;
  }

  void _onProfileEvent(ProfileEvent event) {
    switch (event) {
      case ProfileRewriteStarted():
        _setEntries([...state.entries, RewriteEntry()]);
      case ProfileRewriteDone(:final version):
        _setEntries([
          for (final entry in state.entries)
            if (entry is! RewriteEntry) entry,
          EventLine(ProfileChange.rewritten, version),
        ]);
    }
  }

  Iterable<ChatEntry> get _withoutTyping =>
      state.entries.where((entry) => entry is! TypingIndicator);

  void _setEntries(List<ChatEntry> entries) =>
      state = state.copyWith(entries: entries);

  void _replace(ChatEntry old, ChatEntry updated) {
    _setEntries([
      for (final entry in state.entries) entry.id == old.id ? updated : entry,
    ]);
  }
}
