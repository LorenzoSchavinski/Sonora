import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../api/api_error.dart';
import '../../../api/models/profile.dart';
import '../../../api/models/proposal.dart';
import '../../../app/theme/tokens.dart';
import '../../../app/theme/typography.dart';
import '../../../l10n/error_text.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../state/chat_controller.dart';
import '../../../state/chat_entry.dart';
import '../../../widgets/buttons/link_button.dart';
import '../../../widgets/buttons/outline_button.dart';
import '../../../widgets/buttons/primary_button.dart';
import '../../../widgets/fields/inline_error.dart';
import '../../../widgets/icons/icons.dart';
import '../../../widgets/sheet/sonora_sheet.dart';
import '../../../widgets/taste/display_text_field.dart';
import '../../../widgets/taste/taste_draft.dart';
import '../../../widgets/taste/taste_field_labels.dart';
import '../../../widgets/taste/taste_list_fields.dart';

class ProposalCard extends ConsumerWidget {
  const ProposalCard({required this.entry, super.key});

  final ProposalEntry entry;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final colors = context.colors;
    final accepted = entry.status == ProposalStatus.accepted;
    return Container(
      padding: const EdgeInsets.fromLTRB(20, 18, 20, 16),
      decoration: BoxDecoration(
        color: colors.surfacePanel,
        border: Border.all(
          color: accepted || entry.highlighted
              ? colors.moss.withValues(alpha: 0.35)
              : Colors.transparent,
        ),
        borderRadius: BorderRadius.circular(SonoraRadii.panel),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            AppText.of(context).profileSuggestionLabel.toUpperCase(),
            style: SonoraText.tasteLabel.copyWith(color: colors.moss),
          ),
          const SizedBox(height: 8),
          _change(context),
          const SizedBox(height: 14),
          if (entry.status.open) _actions(context, ref) else _resolved(context),
          if (entry.status == ProposalStatus.failed) _errorRow(context),
        ],
      ),
    );
  }

  /// The change as diff lines, or the backend's summary when it carries none.
  Widget _change(BuildContext context) {
    final colors = context.colors;
    final proposal = entry.proposal;
    if (!proposal.hasDiff) {
      return Text(
        entry.summary,
        style: SonoraText.body.copyWith(height: 1.35, color: colors.ink),
      );
    }
    final text = AppText.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        for (final line in proposal.removed) _line(colors, line, removed: true),
        for (final line in proposal.added) _line(colors, line),
        for (final list in featureLists) ...[
          for (final term in proposal.moves(list).remove)
            _line(
              colors,
              '${tasteFieldLabel(text, list)}: $term',
              removed: true,
            ),
          for (final term in proposal.moves(list).add)
            _line(colors, '${tasteFieldLabel(text, list)}: $term'),
        ],
      ],
    );
  }

  Widget _line(SonoraColors colors, String body, {bool removed = false}) =>
      Text(
        '${removed ? '−' : '+'} $body',
        style: SonoraText.body.copyWith(
          height: 1.35,
          color: removed ? colors.text3 : colors.ink,
          decoration: removed ? TextDecoration.lineThrough : null,
        ),
      );

  Widget _actions(BuildContext context, WidgetRef ref) {
    final text = AppText.of(context);
    final chat = ref.read(chatProvider.notifier);
    final busy = entry.status == ProposalStatus.confirming;
    return Row(
      mainAxisAlignment: MainAxisAlignment.spaceBetween,
      children: [
        Flexible(
          child: Row(
            mainAxisSize: MainAxisSize.min,
            spacing: 10,
            children: [
              Flexible(
                child: PrimaryButton(
                  label: text.acceptLabel,
                  small: true,
                  busy: busy,
                  onPressed: () => chat.resolveProposal(entry, accept: true),
                ),
              ),
              Flexible(
                child: OutlineButton(
                  label: text.rejectLabel,
                  small: true,
                  onPressed: busy
                      ? null
                      : () => chat.resolveProposal(entry, accept: false),
                ),
              ),
            ],
          ),
        ),
        LinkButton(
          label: text.editLabel,
          color: context.colors.text2,
          onPressed: busy ? null : () => _edit(context),
        ),
      ],
    );
  }

  Widget _resolved(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    // A superseded proposal never got a verdict, so it reads like a declined one.
    final declined =
        entry.status == ProposalStatus.rejected ||
        entry.status == ProposalStatus.superseded;
    final markColor = declined ? colors.text3 : colors.moss;
    final label = switch (entry.status) {
      ProposalStatus.rejected => text.declinedLabel,
      ProposalStatus.superseded => text.replacedLabel,
      _ when entry.edited => text.acceptedWithEditsLabel,
      _ => text.acceptedLabel,
    };
    return Row(
      children: [
        declined
            ? Text('—', style: TextStyle(color: markColor))
            : SonoraIcon(SonoraGlyph.check, size: 14, color: markColor),
        const SizedBox(width: 8),
        Flexible(
          child: Text(
            label,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: SonoraText.explanation.copyWith(color: colors.text2),
          ),
        ),
      ],
    );
  }

  Widget _errorRow(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Padding(
      padding: const EdgeInsets.only(top: 10),
      child: Text(
        entry.error ??
            clientErrorText(text, entry.errorKind) ??
            text.genericErrorMessage,
        style: SonoraText.explanation.copyWith(color: colors.error),
      ),
    );
  }

  Future<void> _edit(BuildContext context) {
    final text = AppText.of(context);
    return showSonoraSheet<void>(
      context,
      title: text.editSuggestionSheetTitle,
      lead: text.editSuggestionSheetLead,
      body: _EditForm(entry: entry),
    );
  }
}

/// Owns its fields: the sheet's close animation outlives the popped future.
class _EditForm extends ConsumerStatefulWidget {
  const _EditForm({required this.entry});

  final ProposalEntry entry;

  @override
  ConsumerState<_EditForm> createState() => _EditFormState();
}

class _EditFormState extends ConsumerState<_EditForm> {
  late final ProposedProfile _proposed = widget.entry.proposal.proposed;
  late final TextEditingController _displayText = TextEditingController(
    text: _proposed.displayText,
  );
  late final TasteDraft _taste = TasteDraft(_proposed.features);
  bool _saving = false;
  var _unknownTerms = const <String, String>{};
  String? _blankDisplayError;

  @override
  void dispose() {
    _displayText.dispose();
    _taste.dispose();
    super.dispose();
  }

  /// Only the fields changed from the proposal; the backend replaces each whole.
  EditedValues _edits(TasteFeatures lists) {
    final original = _proposed.features;
    List<String>? changed(String list, List<String> typed) =>
        _taste.listChanged(list, original) ? typed : null;
    final displayText = _displayText.text.trim();
    return EditedValues(
      displayText: displayText == _proposed.displayText.trim()
          ? null
          : displayText,
      genres: changed('genres', lists.genres),
      instruments: changed('instruments', lists.instruments),
      artistsCore: changed('artists_core', lists.artistsCore),
      avoid: changed('avoid', lists.avoid),
    );
  }

  /// Unknown terms keep the sheet open; any other outcome lands on the card.
  Future<void> _save() async {
    if (_saving) return;
    if (_displayText.text.trim().isEmpty) {
      setState(() => _blankDisplayError = AppText.of(context).editorBlankDisplayText);
      return;
    }
    final lists = _taste.applyTo(_proposed.features);
    final edits = _edits(lists);
    setState(() {
      _saving = true;
      _unknownTerms = const {};
      _blankDisplayError = null;
    });
    try {
      await ref
          .read(chatProvider.notifier)
          .resolveProposal(
            widget.entry,
            accept: true,
            edited: edits.isEmpty ? null : edits,
          );
    } on ApiError catch (error) {
      if (!mounted) return;
      setState(() {
        _saving = false;
        _unknownTerms = unknownTermsByList(error.terms, lists);
      });
      return;
    }
    // A sheet dismissed mid-save is already gone; popping again would close the chat.
    if (mounted) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) {
    final text = AppText.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        DisplayTextField(controller: _displayText),
        if (_blankDisplayError case final message?) InlineError(message),
        const SizedBox(height: 14),
        TasteListFields(fields: _taste.fields, unknownTerms: _unknownTerms),
        const SizedBox(height: 6),
        Row(
          spacing: 18,
          children: [
            Expanded(
              child: PrimaryButton(
                label: text.saveAndAcceptLabel,
                sheet: true,
                busy: _saving,
                onPressed: _save,
              ),
            ),
            LinkButton(
              label: text.cancelLabel,
              onPressed: _saving ? null : () => Navigator.of(context).pop(),
            ),
          ],
        ),
      ],
    );
  }
}
