import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../api/api_error.dart';
import '../../../api/models/profile.dart';
import '../../../l10n/error_text.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../state/profile_controller.dart';
import '../../../widgets/buttons/link_button.dart';
import '../../../widgets/buttons/primary_button.dart';
import '../../../widgets/controls/mode_toggle.dart';
import '../../../widgets/fields/inline_error.dart';
import '../../../widgets/sheet/sonora_sheet.dart';
import '../../../widgets/taste/display_text_field.dart';
import '../../../widgets/taste/taste_draft.dart';
import '../../../widgets/taste/taste_list_fields.dart';

/// Sheet form over the profile: the raw display text, or the taste lists.
Future<void> showProfileEditor(BuildContext context, WidgetRef ref) {
  final text = AppText.of(context);
  final profile = ref.read(profileProvider).requireValue.profile!;
  final mode = ValueNotifier<int>(0);
  return showSonoraSheet<void>(
    context,
    title: text.editProfileSheetTitle,
    lead: text.editProfileSheetLead,
    aside: ValueListenableBuilder<int>(
      valueListenable: mode,
      builder: (context, index, _) => ModeToggle(
        labels: [text.modeSimple, text.modeAdvanced],
        index: index,
        onChanged: (value) => mode.value = value,
      ),
    ),
    body: _EditorForm(profile: profile, mode: mode),
  );
}

/// Owns the sheet's fields: the close animation outlives the sheet's future.
class _EditorForm extends ConsumerStatefulWidget {
  const _EditorForm({required this.profile, required this.mode});

  final Profile profile;
  final ValueNotifier<int> mode;

  @override
  ConsumerState<_EditorForm> createState() => _EditorFormState();
}

class _EditorFormState extends ConsumerState<_EditorForm> {
  late final TextEditingController _displayText = TextEditingController(
    text: widget.profile.displayText,
  );
  late final TasteDraft _taste = TasteDraft(widget.profile.tasteFeatures);
  bool _saving = false;
  String? _error;
  var _unknownTerms = const <String, String>{};

  @override
  void dispose() {
    // The aside shares this notifier and unmounts with the form.
    widget.mode.dispose();
    _displayText.dispose();
    _taste.dispose();
    super.dispose();
  }

  /// True once saved; false leaves the sheet open on the error it hit.
  Future<bool> _save() async {
    if (_saving) return false;
    final text = AppText.of(context);
    if (widget.mode.value == 0 && _displayText.text.trim().isEmpty) {
      setState(() => _error = text.editorBlankDisplayText);
      return false;
    }
    final controller = ref.read(profileProvider.notifier);
    final lists = _taste.applyTo(widget.profile.tasteFeatures);
    setState(() {
      _saving = true;
      _error = null;
      _unknownTerms = const {};
    });
    var done = false;
    String? error;
    var unknownTerms = const <String, String>{};
    try {
      if (widget.mode.value == 0) {
        await controller.saveDisplayText(_displayText.text);
      } else {
        await controller.saveTasteFeatures(lists);
      }
      done = true;
    } on ApiError catch (e) {
      if (!mounted) return false;
      if (e.code == 'version_conflict') {
        final reloaded = ref.read(profileProvider).valueOrNull?.profile;
        if (reloaded != null) _taste.reset(reloaded.tasteFeatures);
        error = reloaded != null
            ? text.detailVersionConflict
            : text.genericErrorMessage;
      } else {
        unknownTerms = unknownTermsByList(e.terms, lists);
        if (unknownTerms.isEmpty) {
          error =
              e.message ??
              clientErrorText(text, e.kind) ??
              text.genericErrorMessage;
        }
      }
    } finally {
      if (mounted) {
        setState(() {
          _saving = false;
          _error = error;
          _unknownTerms = unknownTerms;
        });
      }
    }
    return done;
  }

  @override
  Widget build(BuildContext context) {
    return ValueListenableBuilder<int>(
      valueListenable: widget.mode,
      builder: (context, index, _) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          // Both modes stay mounted so a focused field is never disposed mid-switch.
          IndexedStack(
            index: index,
            alignment: Alignment.topLeft,
            children: [
              DisplayTextField(controller: _displayText),
              TasteListFields(
                fields: _taste.fields,
                unknownTerms: _unknownTerms,
              ),
            ],
          ),
          if (_error case final message?) InlineError(message),
          const SizedBox(height: 6),
          _EditorActions(onSave: _save, busy: _saving),
        ],
      ),
    );
  }
}

class _EditorActions extends StatelessWidget {
  const _EditorActions({required this.onSave, required this.busy});

  final Future<bool> Function() onSave;
  final bool busy;

  @override
  Widget build(BuildContext context) {
    final text = AppText.of(context);
    return Row(
      spacing: 18,
      children: [
        Expanded(
          child: PrimaryButton(
            label: text.saveLabel,
            sheet: true,
            busy: busy,
            onPressed: () async {
              final navigator = Navigator.of(context);
              final done = await onSave();
              if (done) navigator.pop();
            },
          ),
        ),
        LinkButton(
          label: text.cancelLabel,
          onPressed: busy ? null : () => Navigator.pop(context),
        ),
      ],
    );
  }
}
