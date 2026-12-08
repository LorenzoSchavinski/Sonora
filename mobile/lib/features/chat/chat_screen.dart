import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:just_audio/just_audio.dart';

import '../../app/theme/tokens.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/chat_controller.dart';
import '../../state/chat_entry.dart';
import '../../state/conversations_provider.dart';
import '../../state/preview/player.dart';
import '../../state/profile_controller.dart';
import '../../state/verdict_generation_provider.dart';
import '../../widgets/controls/bottom_nav.dart';
import 'widgets/chat_entry_tile.dart';
import 'widgets/chat_header.dart';
import 'widgets/composer.dart';
import 'widgets/empty_state.dart';
import 'widgets/history_menu.dart';

/// How near the newest entry the transcript has to be for a new card to auto scroll it.
const _bottomThreshold = 120.0;

/// Coalesces same-batch scroll requests so cards landing every [ChatController.cardGap]
/// don't each restart the scroll animation.
const _scrollDebounce = Duration(milliseconds: 200);

class ChatScreen extends ConsumerStatefulWidget {
  const ChatScreen({super.key});

  @override
  ConsumerState<ChatScreen> createState() => _ChatScreenState();
}

class _ChatScreenState extends ConsumerState<ChatScreen> {
  final ScrollController _scroll = ScrollController();
  bool _menuOpen = false;
  Timer? _scrollTimer;

  // Captured in initState: `ref` cannot be touched from dispose().
  late final AudioPlayer _player;

  @override
  void initState() {
    super.initState();
    _player = ref.read(previewPlayerProvider);
    // Post frame: riverpod refuses a state change during build.
    WidgetsBinding.instance.addPostFrameCallback(
      (_) => unawaited(ref.read(chatProvider.notifier).syncVerdicts()),
    );
  }

  @override
  void dispose() {
    _scrollTimer?.cancel();
    _scroll.dispose();
    // Leaving the chat ends its preview.
    unawaited(_player.stop());
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final text = AppText.of(context);
    final entries = ref.watch(chatProvider).entries;
    final profile =
        ref.watch(profileProvider).valueOrNull ?? const ProfileState();
    final sending = ref.watch(chatSendingProvider);
    final chat = ref.read(chatProvider.notifier);
    final blocked = sending || profile.blocked;
    final placeholder = profile.rewriting
        ? text.composerRewritingPlaceholder
        : profile.pendingProposal != null
        ? text.pendingProposalMessage
        : text.composerDefaultPlaceholder;
    ref.listen(chatProvider, (previous, next) {
      if (next.entries.length > (previous?.entries.length ?? 0)) _queueScroll();
    });
    // A library write can land after chat mounted.
    ref.listen(
      verdictGenerationProvider,
      (_, _) => unawaited(chat.syncVerdicts()),
    );
    return Scaffold(
      body: Padding(
        padding: SonoraSpacing.screenPaddingWithNav(context),
        child: Stack(
          children: [
            Column(
              children: [
                ChatHeader(
                  menuOpen: _menuOpen,
                  onToggleMenu: _toggleMenu,
                  onNewConversation: sending ? null : chat.newConversation,
                ),
                const SizedBox(height: 8),
                Expanded(
                  child: entries.isEmpty
                      ? const EmptyState()
                      : _transcript(entries),
                ),
                const SizedBox(height: 8),
                Composer(
                  placeholder: sending
                      ? text.composerDefaultPlaceholder
                      : placeholder,
                  blocked: blocked,
                  onSend: chat.send,
                ),
              ],
            ),
            if (_menuOpen)
              Positioned(
                top: 42,
                left: 0,
                child: HistoryMenu(
                  onSelected: (id) {
                    if (sending) return;
                    setState(() => _menuOpen = false);
                    chat.openConversation(id);
                  },
                ),
              ),
          ],
        ),
      ),
      bottomNavigationBar: const BottomNav(current: NavTab.chat),
    );
  }

  /// The history list is fetched fresh every time the menu opens.
  void _toggleMenu() {
    setState(() => _menuOpen = !_menuOpen);
    if (_menuOpen) ref.invalidate(conversationsProvider);
  }

  /// Reversed so offset zero is the newest entry, where a rebuilt screen opens;
  /// shrink wrapped under a top align so a short transcript still reads from the top.
  Widget _transcript(List<ChatEntry> entries) {
    return Align(
      alignment: Alignment.topCenter,
      child: ListView.separated(
        controller: _scroll,
        reverse: true,
        shrinkWrap: true,
        padding: const EdgeInsets.only(top: 8, bottom: 12),
        itemCount: entries.length,
        separatorBuilder: (_, _) => const SizedBox(height: 14),
        itemBuilder: (context, index) {
          final entry = entries[entries.length - 1 - index];
          return ChatEntryTile(key: ValueKey(entry.id), entry: entry);
        },
      ),
    );
  }

  /// Coalesces the cards of one batch into a single scroll, and leaves the
  /// list alone if the user has scrolled up to read earlier turns.
  void _queueScroll() {
    if (_scroll.hasClients && _scroll.position.pixels > _bottomThreshold) {
      return;
    }
    _scrollTimer?.cancel();
    _scrollTimer = Timer(_scrollDebounce, _scrollToNewest);
  }

  void _scrollToNewest() {
    if (!_scroll.hasClients) return;
    _scroll.animateTo(
      0,
      duration: const Duration(milliseconds: 300),
      curve: SonoraCurves.easeOut,
    );
  }
}
