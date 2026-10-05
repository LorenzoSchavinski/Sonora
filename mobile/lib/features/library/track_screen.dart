import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../api/models/library.dart';
import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/library_controller.dart';
import '../../state/profile_controller.dart';
import '../../widgets/layout/screen_header.dart';
import 'widgets/rewrite_blocker.dart';
import 'widgets/track_detail.dart';

/// How near the end of the list the next page starts loading.
const _loadMoreWithin = 3;

/// The detail pager over the library list, opened on [recommendationId].
class TrackScreen extends ConsumerStatefulWidget {
  const TrackScreen({required this.recommendationId, super.key});

  final int recommendationId;

  @override
  ConsumerState<TrackScreen> createState() => _TrackScreenState();
}

class _TrackScreenState extends ConsumerState<TrackScreen> {
  /// Tracked by id, not index: a search landing can replace the list under the pager.
  late int _shownId = widget.recommendationId;
  late final PageController _pages;

  @override
  void initState() {
    super.initState();
    final index = _indexIn(ref.read(libraryProvider).items);
    _pages = PageController(initialPage: math.max(index, 0));
    // Post frame: riverpod refuses a state change during build.
    WidgetsBinding.instance.addPostFrameCallback(
      (_) => _follow(ref.read(libraryProvider).items),
    );
  }

  @override
  void dispose() {
    _pages.dispose();
    super.dispose();
  }

  int _indexIn(List<LibraryItem> items) =>
      items.indexWhere((item) => item.recommendationId == _shownId);

  /// Keeps the shown track on screen as the list changes; leaves once it is gone.
  void _follow(List<LibraryItem> items) {
    final index = _indexIn(items);
    if (index < 0) {
      // A second change during the pop transition must not pop the grid too.
      if (ModalRoute.of(context)?.isCurrent ?? false) context.pop();
      return;
    }
    if (_pages.hasClients && _pages.page?.round() != index) {
      _pages.jumpToPage(index);
    }
    _loadMoreNear(index, items.length);
  }

  void _loadMoreNear(int index, int count) {
    if (index >= count - _loadMoreWithin) {
      unawaited(ref.read(libraryProvider.notifier).loadMore());
    }
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final library = ref.watch(libraryProvider);
    final controller = ref.read(libraryProvider.notifier);
    // Keyed on items: only a landed list can move or drop the shown track.
    ref.listen(
      libraryProvider.select((state) => state.items),
      (_, items) => _follow(items),
    );
    final locked =
        library.pending != null ||
        ref.watch(
          profileProvider.select(
            (state) => state.valueOrNull?.rewriting ?? false,
          ),
        );
    return RewriteBlocker(
      child: Scaffold(
        body: Padding(
          padding: SonoraSpacing.screenPadding(context),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              ScreenHeader(
                onBack: () => context.pop(),
                title: Text(
                  AppText.of(context).navLibraryLabel,
                  style: SonoraText.body.copyWith(
                    fontSize: 18,
                    color: colors.ink,
                  ),
                ),
              ),
              Expanded(
                child: PageView.builder(
                  controller: _pages,
                  itemCount: library.items.length,
                  onPageChanged: (index) {
                    final items = ref.read(libraryProvider).items;
                    _shownId = items[index].recommendationId;
                    _loadMoreNear(index, items.length);
                  },
                  itemBuilder: (context, index) {
                    final item = library.items[index];
                    return TrackDetail(
                      key: ValueKey(item.recommendationId),
                      item: item,
                      verdict: library.verdictOf(item),
                      onVerdict: locked
                          ? null
                          : (sentiment) => unawaited(
                              controller.setVerdict(item, sentiment),
                            ),
                    );
                  },
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
