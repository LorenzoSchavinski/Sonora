import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../api/api_error.dart';
import '../../api/models/profile.dart';
import '../../app/input_limits.dart';
import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/profile_controller.dart';
import '../../widgets/fields/inline_error.dart';
import '../../widgets/layout/screen_header.dart';
import '../../widgets/layout/screen_loading.dart';
import '../../widgets/motion/rise_in.dart';
import '../../widgets/taste/taste_draft.dart';
import 'widgets/edit_pill.dart';
import 'widgets/editable_line.dart';
import 'widgets/taste_threads.dart';

enum _SaveOutcome { success, unknownTerms, conflict, failed }

/// What a save attempt produced, applied to state only outside deactivate().
class _PersistResult {
  const _PersistResult(this.outcome, {this.unknownTerms = const {}});

  final _SaveOutcome outcome;
  final Map<String, String> unknownTerms;

  bool get success => outcome == _SaveOutcome.success;
}

/// The whole profile, editable in place.
class ProfileDetailScreen extends ConsumerStatefulWidget {
  const ProfileDetailScreen({super.key});

  @override
  ConsumerState<ProfileDetailScreen> createState() =>
      _ProfileDetailScreenState();
}

class _ProfileDetailScreenState extends ConsumerState<ProfileDetailScreen> {
  TextEditingController? _prose;
  TasteDraft? _taste;
  bool _saveFailed = false;
  bool _conflict = false;
  bool _blankError = false;
  Map<String, String> _unknownTerms = const {};
  bool _saving = false;

  bool get _editing => _prose != null;

  bool get _hasError =>
      _saveFailed || _conflict || _blankError || _unknownTerms.isNotEmpty;

  @override
  void deactivate() {
    // Leaving mid-edit saves without touching state, unless the user already saw this edit's error.
    if (_editing && !_hasError && !_saving) unawaited(_persist());
    super.deactivate();
  }

  @override
  void dispose() {
    if (_editing) _release();
    super.dispose();
  }

  Future<void> _toggleEdit() async {
    if (_saving) return;
    if (_editing) {
      final saved = await _save();
      if (saved && mounted) setState(_release);
      return;
    }
    final profile = ref.read(profileProvider).value?.profile;
    if (profile == null) return;
    setState(() {
      _saveFailed = false;
      _conflict = false;
      _blankError = false;
      _unknownTerms = const {};
      _prose = TextEditingController(text: _proseOf(profile));
      _taste = TasteDraft(profile.tasteFeatures);
    });
  }

  void _release() {
    _prose!.dispose();
    _taste!.dispose();
    _prose = null;
    _taste = null;
  }

  /// Saves and reflects the result in state; only safe outside deactivate().
  Future<bool> _save() async {
    if (_prose!.text.trim().isEmpty) {
      setState(() => _blankError = true);
      return false;
    }
    setState(() {
      _saving = true;
      _blankError = false;
    });
    final result = await _persist();
    if (mounted) {
      setState(() {
        _saving = false;
        _saveFailed = result.outcome == _SaveOutcome.failed;
        _conflict = result.outcome == _SaveOutcome.conflict;
        _unknownTerms = result.unknownTerms;
      });
    }
    return result.success;
  }

  /// Runs the save; api refusals come back as outcomes, so a leaving screen stays safe.
  Future<_PersistResult> _persist() async {
    final profile = ref.read(profileProvider).value?.profile;
    if (profile == null) return const _PersistResult(_SaveOutcome.success);
    final controller = ref.read(profileProvider.notifier);
    final taste = _taste!;
    final displayText = _prose!.text.trim();
    final features = taste.applyTo(profile.tasteFeatures);
    final tasteChanged = taste.changedFrom(profile.tasteFeatures);
    try {
      // A blank summary is never sent; leaving mid-edit still saves the list changes.
      if (displayText.isNotEmpty && displayText != _proseOf(profile)) {
        await controller.saveDisplayText(displayText);
      }
      if (tasteChanged) await controller.saveTasteFeatures(features);
      return const _PersistResult(_SaveOutcome.success);
    } on ApiError catch (error) {
      final unknownTerms = unknownTermsByList(error.terms, features);
      if (unknownTerms.isNotEmpty) {
        return _PersistResult(
          _SaveOutcome.unknownTerms,
          unknownTerms: unknownTerms,
        );
      }
      if (error.code == 'version_conflict') {
        // Only touches this state's own controllers, so it must stay mounted.
        if (!mounted) return const _PersistResult(_SaveOutcome.failed);
        final reloaded = ref.read(profileProvider).valueOrNull?.profile;
        if (reloaded == null) return const _PersistResult(_SaveOutcome.failed);
        _prose!.text = _proseOf(reloaded);
        taste.reset(reloaded.tasteFeatures);
        return const _PersistResult(_SaveOutcome.conflict);
      }
      return const _PersistResult(_SaveOutcome.failed);
    }
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final profileState = ref.watch(profileProvider);
    if (profileState.isLoading) return const ScreenLoading();
    final state = profileState.value;
    final profile = state?.profile;
    // The router sends a session without a profile to /setup.
    if (profile == null) return const ScreenLoading();
    final presentation = profile.presentation;
    final padding = SonoraSpacing.screenPadding(context);
    return Scaffold(
      body: Padding(
        // The header sits 6 px higher here than on the other screens.
        padding: padding.copyWith(top: padding.top - 6),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            RiseIn(
              index: 0,
              child: ScreenHeader(
                onBack: () => context.pop(),
                titleGap: 4,
                title: Text(
                  AppText.of(context).backToProfileLabel,
                  style: SonoraText.body.copyWith(
                    fontSize: 18,
                    color: colors.ink,
                  ),
                ),
                trailing: EditPill(
                  editing: _editing,
                  enabled: !state!.blocked,
                  busy: _saving,
                  onPressed: _toggleEdit,
                ),
              ),
            ),
            Expanded(
              child: SingleChildScrollView(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    const SizedBox(height: 26),
                    _ProseSection(
                      lines: presentation.lines,
                      prose: _prose,
                      errorMessage: _blankError
                          ? AppText.of(context).editorBlankDisplayText
                          : _saveFailed
                          ? AppText.of(context).detailSaveError
                          : _conflict
                          ? AppText.of(context).detailVersionConflict
                          : null,
                    ),
                    RiseIn(
                      index: 3,
                      child: Container(
                        height: 1,
                        width: double.infinity,
                        color: colors.divider,
                      ),
                    ),
                    const SizedBox(height: 26),
                    _ThreadsSection(
                      threads: presentation.threads,
                      controllers: _taste?.fields,
                      unknownTerms: _unknownTerms,
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

String _proseOf(Profile profile) => profile.presentation.lines.join('\n');

class _ProseSection extends StatelessWidget {
  const _ProseSection({
    required this.lines,
    required this.prose,
    required this.errorMessage,
  });

  final List<String> lines;
  final TextEditingController? prose;

  /// Save-failure or conflict copy, near the header's done control; null when clean.
  final String? errorMessage;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    final editing = prose != null;
    final proseStyle = SonoraText.body.copyWith(
      height: 1.5,
      color: colors.prose,
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        RiseIn(
          index: 1,
          child: Text(
            text.detailHeadline,
            style: SonoraText.pageHeadline.copyWith(
              fontSize: 31,
              color: colors.ink,
            ),
          ),
        ),
        if (editing && errorMessage != null) InlineError(errorMessage!),
        if (editing) ...[
          const SizedBox(height: 6),
          Text(
            text.detailEditingHint,
            style: SonoraText.tiny.copyWith(color: colors.text3),
          ),
          const SizedBox(height: 8),
        ] else
          const SizedBox(height: 14),
        RiseIn(
          index: 2,
          child: editing
              ? EditableLine(
                  text: prose!.text,
                  controller: prose,
                  maxLength: displayTextMaxLength,
                  style: proseStyle,
                )
              : Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    for (final line in lines)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 18),
                        child: Text(line, style: proseStyle),
                      ),
                  ],
                ),
        ),
      ],
    );
  }
}

class _ThreadsSection extends StatelessWidget {
  const _ThreadsSection({
    required this.threads,
    required this.controllers,
    required this.unknownTerms,
  });

  final Map<String, String> threads;
  final Map<String, TextEditingController>? controllers;
  final Map<String, String> unknownTerms;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        RiseIn(
          index: 4,
          child: Text(
            AppText.of(context).tasteThreadsTitle,
            style: SonoraText.sectionHeadline.copyWith(
              fontSize: 32,
              color: context.colors.ink,
            ),
          ),
        ),
        const SizedBox(height: 10),
        TasteThreads(
          threads: threads,
          controllers: controllers,
          unknownTerms: unknownTerms,
        ),
      ],
    );
  }
}
