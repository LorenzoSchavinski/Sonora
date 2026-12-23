# sonora mobile

[Versão em português](README.md)

Flutter client for Sonora, the conversational music recommendation app.
Platforms: Android and iOS, from the same codebase.

## Requirements

- Flutter with Dart SDK `^3.11.5` (see `pubspec.yaml`)
- Android emulator or physical device

## Running against the backend

1. In `lib/app/app_config.dart`, set `apiBaseUrl` to `http://127.0.0.1:8765`. The
   committed value is the IP of the server used during the thesis, which has been
   shut down.
2. Start the backend on port 8765 by following "Running" in the root
   [`README.en.md`](../README.en.md) (sync, `.env`, required migration and startup).
   Without the migration, the backend does not start.
3. Download the dependencies and generate the l10n code in `lib/l10n/generated/`:

```powershell
flutter pub get
```

4. On Android, forward the port to the emulator or device and run the app:

```powershell
adb reverse tcp:8765 tcp:8765
flutter run
```

### iOS

Requires macOS with Xcode. On the simulator, `127.0.0.1` works. On a physical
iPhone, set `apiBaseUrl` to the IP of the backend machine on the local network (for
example `http://192.168.0.10:8765`). `Info.plist` already allows plain http (see
"Build"). Then run `flutter run`.

## Tests

```powershell
flutter test
```

The test doubles are in `test/support/`, including `FakeApi`, an in-memory fake
backend used to run the suite without depending on the real backend.

## Build

On Android, plain http is only allowed for the hosts listed in
`android/app/src/main/res/xml/network_security_config.xml` (the old server's IP,
`127.0.0.1` and `localhost`). Any other server needs https or an entry in that file.

On iOS, `ios/Runner/Info.plist` sets `NSAllowsArbitraryLoads` to true, which allows
plain http to any host.

## Localization (l10n)

The texts are in `lib/l10n/arb/app_pt.arb` and `lib/l10n/arb/app_en.arb`. The code
generated from them (`lib/l10n/generated/`) is not versioned (`.gitignore`). Run
`flutter pub get` (or `flutter gen-l10n`) to generate it locally before compiling.

## Folder map

- `lib/api/`: `SonoraApi` abstraction, HTTP implementation, response models
- `lib/app/`: API config, router, theme tokens, typography, `MaterialApp` shell
- `lib/state/`: riverpod controllers: api, settings, profile, chat, auth, clock
- `lib/features/`: one screen per feature, each with its own `widgets/`
- `lib/widgets/`: shared building blocks: buttons, fields, brand, sheet, motion, icons
- `lib/l10n/`: localized texts (pt/en) and formatting helpers
