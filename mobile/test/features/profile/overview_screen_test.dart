import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/models/profile.dart';
import 'package:sonora/api/models/rewrite.dart';
import 'package:sonora/api/sonora_api.dart';
import 'package:sonora/features/profile/overview_screen.dart';
import 'package:sonora/features/profile/widgets/service_tiles.dart';
import 'package:sonora/state/api_provider.dart';
import 'package:sonora/state/profile_controller.dart';

import '../../support/fake_api.dart';
import '../../support/prefs.dart';
import '../../support/pump.dart';
import '../../support/pump_app.dart';

void main() {
  testWidgets('the tiles show the profile catalog and a tap saves it', (
    tester,
  ) async {
    final api = _CatalogApi();
    final container = ProviderContainer(
      overrides: [
        apiProvider.overrideWithValue(api),
        await mockPrefsOverride(),
      ],
    );
    addTearDown(container.dispose);
    await container.read(profileProvider.future);

    await pumpApp(tester, const ProfileOverviewScreen(), container: container);
    await pumpFor(tester, const Duration(milliseconds: 1600));

    expect(
      tester.widget<ServiceTiles>(find.byType(ServiceTiles)).selected,
      'deezer',
    );

    await tester.ensureVisible(find.text('youtube'));
    await tester.pump();
    await tester.tap(find.text('youtube'));
    await tester.pump();

    expect(api.catalogEdits, ['youtube']);
  });
}

Profile _profileOn(String catalog) => Profile(
  displayText: 'warm indie and soul',
  tasteFeatures: const TasteFeatures(),
  version: 1,
  preferredCatalog: catalog,
);

/// An api whose profile already sits on deezer, recording every catalog edit.
class _CatalogApi extends FakeApi {
  final catalogEdits = <String?>[];

  @override
  Future<MeResult> me() async => MeResult(profile: _profileOn('deezer'));

  @override
  Future<EditResult> editProfile({
    String? displayText,
    String? preferredCatalog,
    String? language,
    List<String>? genres,
    List<String>? instruments,
    List<String>? artistsCore,
    List<String>? avoid,
    int? expectedVersion,
  }) async {
    catalogEdits.add(preferredCatalog);
    return EditResult(
      profile: _profileOn(preferredCatalog!),
      rewrite: RewriteFields.none,
    );
  }
}
