# sonora mobile

Cliente Flutter do Sonora, o app de recomendação musical conversacional.
Plataforma alvo: Android. Existe um scaffold iOS (`mobile/ios/`), mas não é
buildado nem testado.

## Requisitos

- Flutter SDK `^3.11.5` (ver `pubspec.yaml`)
- Emulador Android ou dispositivo físico

## Configurando o backend

O app aponta para a URL fixada em `lib/app/app_config.dart` (`apiBaseUrl`,
padrão `http://34.151.219.130:8765`). Para apontar para outro backend, edite
essa string diretamente; o http puro só é permitido para esse IP em
`android/app/src/main/res/xml/network_security_config.xml`.

## Rodando contra o backend

Na raiz do repositório, suba o backend na porta usada pelo app:

```powershell
uv run uvicorn app.main:app --reload --app-dir backend --host 0.0.0.0 --port 8765
```

Com o backend no ar, encaminhe a porta para o emulador ou dispositivo e rode
o app:

```powershell
adb reverse tcp:8765 tcp:8765
flutter run
```

## Testes

```powershell
flutter test
```

Os dublês de teste ficam em `test/support/`, incluindo `FakeApi`, um
backend falso em memória usado para rodar a suíte sem depender do backend
real.

## Build

Builds debug (`flutter run`) permitem HTTP puro só em modo debug
(`android/app/src/debug/AndroidManifest.xml`, `usesCleartextTraffic`). Um
build release precisa de HTTPS ou de uma configuração de cleartext própria.

## Localização (l10n)

Os textos ficam em `lib/l10n/arb/app_pt.arb` e `lib/l10n/arb/app_en.arb`. O
código gerado a partir deles (`lib/l10n/generated/`) não é versionado
(`.gitignore`); rode `flutter pub get` (ou `flutter gen-l10n`) para gerá-lo
localmente antes de compilar.

## Mapa de pastas

- `lib/api/` — abstração `SonoraApi`, implementação HTTP, modelos de resposta
- `lib/app/` — config da API, roteador, tokens de tema, tipografia, shell do `MaterialApp`
- `lib/state/` — controllers riverpod: api, settings, profile, chat, auth, clock
- `lib/features/` — uma tela por feature, cada uma com seu próprio `widgets/`
- `lib/widgets/` — blocos compartilhados: botões, campos, marca, sheet, motion, ícones
- `lib/l10n/` — textos localizados (pt/en) e helpers de formatação
