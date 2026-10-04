import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../api/models/generation_job.dart';
import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/generate_request_provider.dart';
import '../../widgets/brand/wordmark.dart';
import '../../widgets/buttons/primary_button.dart';
import '../../widgets/controls/segmented_pill.dart';
import '../../widgets/fields/pill_field.dart';
import '../../widgets/icons/icons.dart';
import '../../widgets/layout/screen_header.dart';
import '../../widgets/motion/rise_in.dart';
import 'widgets/record_doodle.dart';
import 'widgets/taste_text_area.dart';

/// Mirrors the backend importer's `_detect_source`: same hosts, same paths.
final RegExp _playlistUrl = RegExp(
  r'^https?://(?:'
  r'(?:open\.|www\.)?spotify\.com/playlist'
  r'|(?:music\.|www\.)?youtube\.com/(?:playlist|[^#]*[?&]list=)'
  r'|link\.deezer\.com(?:[/?#]|$)'
  r'|(?:www\.)?deezer\.com/(?:[a-z]{2}/)?playlist'
  r')',
);

class SetupScreen extends ConsumerStatefulWidget {
  const SetupScreen({super.key});

  @override
  ConsumerState<SetupScreen> createState() => _SetupScreenState();
}

class _SetupScreenState extends ConsumerState<SetupScreen> {
  final TextEditingController _description = TextEditingController();
  final TextEditingController _url = TextEditingController();
  GenerationSource _source = GenerationSource.description;
  String? _error;

  bool get _describing => _source == GenerationSource.description;

  @override
  void dispose() {
    _description.dispose();
    _url.dispose();
    super.dispose();
  }

  void _switchTo(int index) => setState(() {
    _source = GenerationSource.values[index];
    _error = null;
  });

  void _submit() {
    // Still handed over: /generating has not mounted and picked it up yet.
    if (ref.read(generateRequestProvider) != null) return;
    final text = AppText.of(context);
    final value = (_describing ? _description : _url).text.trim();
    final error = _describing
        ? (value.length < 12 ? text.setupDescriptionTooShort : null)
        : (_playlistUrl.hasMatch(value) ? null : text.setupInvalidPlaylistLink);
    setState(() => _error = error);
    if (error != null) return;
    FocusScope.of(context).unfocus();
    ref.read(generateRequestProvider.notifier).state = GenerateRequest(
      _source,
      value,
    );
    context.push('/generating');
  }

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Scaffold(
      body: Padding(
        padding: SonoraSpacing.screenPadding(context),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            RiseIn(
              index: 0,
              child: ScreenHeader(
                onBack: () => context.go('/welcome'),
                title: const Wordmark(small: true),
              ),
            ),
            Expanded(
              child: SingleChildScrollView(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Padding(
                      padding: const EdgeInsets.only(top: 40),
                      child: RiseIn(
                        index: 1,
                        child: Text(
                          text.setupHeadline,
                          style: SonoraText.pageHeadline.copyWith(
                            letterSpacing: -1.2,
                            color: colors.ink,
                          ),
                        ),
                      ),
                    ),
                    const Row(
                      crossAxisAlignment: CrossAxisAlignment.end,
                      spacing: SonoraSpacing.s8,
                      children: [
                        Expanded(child: _Lead()),
                        RiseIn(index: 2, child: RecordDoodle()),
                      ],
                    ),
                    Padding(
                      padding: const EdgeInsets.only(top: 26),
                      child: RiseIn(
                        index: 3,
                        child: SegmentedPill(
                          options: [
                            SegmentOption(
                              SonoraGlyph.pencil,
                              text.setupTabDescribe,
                            ),
                            SegmentOption(
                              SonoraGlyph.spotify,
                              text.setupTabImport,
                            ),
                          ],
                          index: _source.index,
                          onChanged: _switchTo,
                        ),
                      ),
                    ),
                    Padding(
                      padding: const EdgeInsets.fromLTRB(0, 18, 0, 22),
                      child: SizedBox(
                        // Keeps the caret visible instead of collapsing under the keyboard.
                        height: 240,
                        child: RiseIn(
                          index: 4,
                          child: _describing
                              ? TasteTextArea(
                                  controller: _description,
                                  error: _error,
                                )
                              : _PlaylistField(
                                  controller: _url,
                                  error: _error,
                                ),
                        ),
                      ),
                    ),
                    RiseIn(
                      index: 5,
                      child: PrimaryButton(
                        label: text.setupSubmit,
                        trailingArrow: true,
                        onPressed: _submit,
                      ),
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

class _Lead extends StatelessWidget {
  const _Lead();

  @override
  Widget build(BuildContext context) {
    return RiseIn(
      index: 2,
      child: Padding(
        padding: const EdgeInsets.only(top: 12),
        child: Text(
          AppText.of(context).setupLead,
          style: SonoraText.body.copyWith(color: context.colors.text2),
        ),
      ),
    );
  }
}

class _PlaylistField extends StatelessWidget {
  const _PlaylistField({required this.controller, this.error});

  final TextEditingController controller;
  final String? error;

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        PillField(
          label: text.setupPlaylistLabel,
          controller: controller,
          placeholder: 'https://open.spotify.com/playlist/…',
          keyboardType: TextInputType.url,
          leading: SonoraIcon(
            SonoraGlyph.spotify,
            size: 20,
            color: colors.text2,
          ),
          error: error,
        ),
        if (error == null)
          Padding(
            padding: const EdgeInsets.only(top: 12, left: 4),
            child: Text(
              text.setupPlaylistHelp,
              style: SonoraText.explanation.copyWith(color: colors.text2),
            ),
          ),
      ],
    );
  }
}
