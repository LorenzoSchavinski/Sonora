import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../api/models/library.dart';
import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/clock_provider.dart';
import '../../state/library_controller.dart';
import '../../widgets/brand/wordmark.dart';
import '../../widgets/buttons/link_button.dart';
import '../../widgets/controls/bottom_nav.dart';
import '../../widgets/controls/segmented_pill.dart';
import '../../widgets/layout/screen_header.dart';
import 'date_sections.dart';
import 'widgets/filter_labels.dart';
import 'widgets/filter_menu.dart';
import 'widgets/library_tile.dart';
import 'widgets/rewrite_blocker.dart';
import 'widgets/search_field.dart';
import 'widgets/section_label.dart';

/// How near the end of the grid the next page starts loading.
const _loadMoreExtent = 600.0;

/// Every track recommended so far, as a sectioned cover grid.
class LibraryScreen extends ConsumerStatefulWidget {
  const LibraryScreen({super.key});

  @override
  ConsumerState<LibraryScreen> createState() => _LibraryScreenState();
}

class _LibraryScreenState extends ConsumerState<LibraryScreen>
    with SingleTickerProviderStateMixin {
  late final TextEditingController _search;
  final _focus = FocusNode();
  final _scroll = ScrollController();
  final _headingKey = GlobalKey();
  final _filterAnchor = LayerLink();

  /// Share of the pill row the header lays out: 1 at rest, 0 while searching.
  late final AnimationController _pills;
  late bool _searching;
  bool _menuOpen = false;

  @override
  void initState() {
    super.initState();
    // Seeded: the list keeps its query across tab switches, the screen does not.
    _search = TextEditingController(text: ref.read(libraryProvider).query);
    _searching = _search.text.isNotEmpty;
    _pills = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 250),
      value: _searching ? 0 : 1,
    );
    _search.addListener(_syncPills);
    _focus.addListener(_syncPills);
    // Post frame: riverpod refuses a state change during build.
    WidgetsBinding.instance.addPostFrameCallback(
      (_) => unawaited(ref.read(libraryProvider.notifier).refresh()),
    );
  }

  @override
  void dispose() {
    _pills.dispose();
    _scroll.dispose();
    _focus.dispose();
    _search.dispose();
    super.dispose();
  }

  void _setMenu(bool open) => setState(() => _menuOpen = open);

  /// Collapses the pill row while searching, trading any hidden part for scroll offset.
  void _syncPills() {
    final searching = _focus.hasFocus || _search.text.isNotEmpty;
    if (searching == _searching) return;
    _searching = searching;
    final offset = _scroll.offset;
    final heading = _headingKey.currentContext!.size!.height;
    final shrink = math.max(offset - heading, 0.0);
    final pills = _pills.value * _FilterHeader.pillHeight;
    if (searching) {
      final hidden = math.min(shrink, pills);
      _scroll.jumpTo(offset - hidden);
      _pills.value = (pills - hidden) / _FilterHeader.pillHeight;
      unawaited(_pills.animateTo(0, curve: SonoraCurves.easeOut));
    } else if (shrink > 0) {
      // Restored already scrolled under the field, as a normal scroll collapse.
      _scroll.jumpTo(offset + _FilterHeader.pillHeight - pills);
      _pills.value = 1;
    } else {
      unawaited(_pills.animateTo(1, curve: SonoraCurves.easeOut));
    }
  }

  @override
  Widget build(BuildContext context) {
    final library = ref.watch(libraryProvider);
    final controller = ref.read(libraryProvider.notifier);
    return RewriteBlocker(
      child: Scaffold(
        body: Padding(
          padding: SonoraSpacing.screenPaddingWithNav(context),
          child: Stack(
            children: [
              NotificationListener<ScrollNotification>(
                onNotification: (notification) {
                  // Depth 0 only: the search field scrolls its own text.
                  if (notification.depth == 0 &&
                      notification.metrics.extentAfter < _loadMoreExtent) {
                    unawaited(controller.loadMore());
                  }
                  return false;
                },
                child: CustomScrollView(
                  controller: _scroll,
                  slivers: [
                    SliverToBoxAdapter(child: _heading(context)),
                    AnimatedBuilder(
                      animation: _pills,
                      builder: (context, _) => SliverPersistentHeader(
                        pinned: true,
                        delegate: _FilterHeader(
                          search: _search,
                          focus: _focus,
                          filter: library.filter,
                          pillShare: _pills.value,
                          filterAnchor: _filterAnchor,
                          onSearch: controller.setQuery,
                          onClear: controller.clearQuery,
                          onFilter: controller.setFilter,
                          onOpenMenu: () => _setMenu(true),
                        ),
                      ),
                    ),
                    ..._grid(context, library),
                  ],
                ),
              ),
              if (_menuOpen) ...[
                // Any tap or drag outside closes the menu before the header can expand.
                Positioned.fill(
                  child: GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTap: () => _setMenu(false),
                    onPanStart: (_) => _setMenu(false),
                  ),
                ),
                // Anchored to the field: a search collapse can leave it below the heading.
                Positioned(
                  top: 0,
                  right: 0,
                  child: CompositedTransformFollower(
                    link: _filterAnchor,
                    targetAnchor: Alignment.bottomRight,
                    followerAnchor: Alignment.topRight,
                    offset: const Offset(0, 8),
                    child: FilterMenu(
                      selected: library.filter,
                      onSelected: (filter) {
                        _setMenu(false);
                        unawaited(controller.setFilter(filter));
                      },
                    ),
                  ),
                ),
              ],
            ],
          ),
        ),
        bottomNavigationBar: const BottomNav(current: NavTab.library),
      ),
    );
  }

  Widget _heading(BuildContext context) => Column(
    key: _headingKey,
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      const ScreenHeader(title: Wordmark(small: true)),
      const SizedBox(height: 22),
      Text(
        AppText.of(context).libraryHeadline,
        style: SonoraText.pageHeadline.copyWith(color: context.colors.ink),
      ),
      const SizedBox(height: 20),
    ],
  );

  List<Widget> _grid(BuildContext context, LibraryState library) {
    final text = AppText.of(context);
    if (library.items.isEmpty) {
      if (library.loading) return const [];
      final filtered =
          library.query.isNotEmpty || library.filter != LibraryFilter.all;
      return [
        SliverFillRemaining(
          hasScrollBody: false,
          child: _Note(
            message: library.error != null
                ? text.libraryLoadError
                : filtered
                ? text.libraryNoMatches
                : text.libraryEmpty,
            onRetry: library.error != null
                ? ref.read(libraryProvider.notifier).refresh
                : null,
          ),
        ),
      ];
    }
    final sections = dateSections(
      library.items,
      ref.watch(clockProvider)(),
      text,
      Localizations.localeOf(context).toLanguageTag(),
    );
    return [
      for (final section in sections) ...[
        SliverToBoxAdapter(child: SectionLabel(section.label)),
        SliverGrid.builder(
          gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
            crossAxisCount: 3,
            mainAxisSpacing: 16,
            crossAxisSpacing: 12,
            // A square cover plus two text lines below it.
            childAspectRatio: 0.66,
          ),
          itemCount: section.items.length,
          itemBuilder: (context, index) {
            final item = section.items[index];
            return LibraryTile(
              key: ValueKey(item.recommendationId),
              item: item,
              verdict: library.verdictOf(item),
            );
          },
        ),
      ],
      const SliverToBoxAdapter(child: SizedBox(height: 16)),
    ];
  }
}

/// Search pinned on top; the filter pills under it collapse as the grid
/// scrolls or while searching, and the search field's filter button takes over.
class _FilterHeader extends SliverPersistentHeaderDelegate {
  _FilterHeader({
    required this.search,
    required this.focus,
    required this.filter,
    required this.pillShare,
    required this.filterAnchor,
    required this.onSearch,
    required this.onClear,
    required this.onFilter,
    required this.onOpenMenu,
  });

  static const double _gap = 10;
  static const double _pill = 48;
  static const double _bottom = 12;

  /// The pill row with its gap above.
  static const double pillHeight = _gap + _pill;

  final TextEditingController search;
  final FocusNode focus;
  final LibraryFilter filter;

  /// Share of [pillHeight] laid out, below 1 while a search collapses it.
  final double pillShare;

  /// Where the filter menu hangs from.
  final LayerLink filterAnchor;
  final ValueChanged<String> onSearch;
  final VoidCallback onClear;
  final ValueChanged<LibraryFilter> onFilter;
  final VoidCallback onOpenMenu;

  @override
  double get minExtent => SearchField.height + _bottom;

  @override
  double get maxExtent => minExtent + pillHeight * pillShare;

  @override
  Widget build(
    BuildContext context,
    double shrinkOffset,
    bool overlapsContent,
  ) {
    final text = AppText.of(context);
    // Search collapse and scroll add up; t reaches 1 when either hides it all.
    final visible = (pillHeight * pillShare - shrinkOffset).clamp(
      0.0,
      pillHeight,
    );
    final t = 1 - visible / pillHeight;
    return ColoredBox(
      color: context.colors.canvas,
      child: Column(
        children: [
          CompositedTransformTarget(
            link: filterAnchor,
            child: SearchField(
              controller: search,
              focus: focus,
              onChanged: onSearch,
              onClear: onClear,
              filter: filter,
              // Fades in over the last third of the collapse.
              buttonOpacity: (3 * t - 2).clamp(0.0, 1.0),
              onFilter: t == 1 ? onOpenMenu : null,
            ),
          ),
          ClipRect(
            child: Align(
              alignment: Alignment.topCenter,
              heightFactor: 1 - t,
              child: Opacity(
                opacity: 1 - t,
                child: Padding(
                  padding: const EdgeInsets.only(top: _gap),
                  child: SegmentedPill(
                    options: [
                      for (final option in LibraryFilter.values)
                        SegmentOption(
                          filterGlyph(option),
                          filterLabel(text, option),
                        ),
                    ],
                    index: filter.index,
                    onChanged: (index) => onFilter(LibraryFilter.values[index]),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  @override
  bool shouldRebuild(_FilterHeader oldDelegate) =>
      oldDelegate.filter != filter || oldDelegate.pillShare != pillShare;
}

class _Note extends StatelessWidget {
  const _Note({required this.message, required this.onRetry});

  final String message;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    final retry = onRetry;
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 30, vertical: 40),
      child: Column(
        mainAxisAlignment: MainAxisAlignment.center,
        spacing: 16,
        children: [
          Text(
            message,
            textAlign: TextAlign.center,
            style: SonoraText.body.copyWith(
              fontSize: 18,
              color: context.colors.text2,
            ),
          ),
          if (retry != null)
            LinkButton(label: AppText.of(context).retryLabel, onPressed: retry),
        ],
      ),
    );
  }
}
