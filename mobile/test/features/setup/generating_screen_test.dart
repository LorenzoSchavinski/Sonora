import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/models/generation_job.dart';
import 'package:sonora/features/setup/generating_screen.dart';
import 'package:sonora/features/setup/widgets/generating_steps.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/generate_request_provider.dart';

import '../../support/fake_api.dart';
import '../../support/fonts.dart';
import '../../support/prefs.dart';
import '../../support/pump_app.dart';

Future<ProviderContainer> _container(FakeApi api) async => ProviderContainer(
  overrides: [
    await mockPrefsOverride(),
    apiProvider.overrideWithValue(api),
    generateRequestProvider.overrideWith(
      (_) => const GenerateRequest(GenerationSource.description, 'warm guitars'),
    ),
  ],
);

/// One poll's worth of time, plus the slack the job start needs first.
const _poll = Duration(milliseconds: 1500);

void main() {
  testWidgets('a failed job stops on the steps and shows the server message', (
    tester,
  ) async {
    await loadDmSans(tester);
    final api = FakeApi()
      ..jobPolls = const [
        GenerationJob(
          status: GenerationStatus.failed,
          source: GenerationSource.playlist,
          error: GenerationFailure(
            message: 'that playlist has fewer than 3 tracks.',
          ),
        ),
      ];
    final container = await _container(api);
    addTearDown(container.dispose);

    await pumpApp(tester, const GeneratingScreen(), container: container);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));
    await tester.pump(_poll);

    expect(find.byType(GeneratingSteps), findsNothing);
    expect(
      find.text('that playlist has fewer than 3 tracks.'),
      findsOneWidget,
    );
  });
}
