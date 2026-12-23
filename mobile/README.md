# sonora mobile

[English version](README.en.md)

Cliente Flutter do Sonora, o app de recomendação musical conversacional.
Plataformas: Android e iOS, a partir do mesmo código.

## Requisitos

- Flutter com Dart SDK `^3.11.5` (ver `pubspec.yaml`)
- Emulador Android ou dispositivo físico

## Rodando contra o backend

1. Em `lib/app/app_config.dart`, defina `apiBaseUrl` como
   `http://127.0.0.1:8765`. O valor versionado é o IP do servidor usado
   durante o trabalho, que foi desligado.
2. Suba o backend na porta 8765 seguindo "Como rodar" no `README.md` da raiz
   (sync, `.env`, migração obrigatória e execução). Sem a migração, o backend
   não sobe.
3. Baixe as dependências e gere o código de l10n em `lib/l10n/generated/`:

```powershell
flutter pub get
```

4. No Android, encaminhe a porta para o emulador ou dispositivo e rode o app:

```powershell
adb reverse tcp:8765 tcp:8765
flutter run
```

### iOS

Exige macOS com Xcode. No simulador, `127.0.0.1` funciona. Num iPhone
físico, use em `apiBaseUrl` o IP da máquina do backend na rede local (por
exemplo `http://192.168.0.10:8765`). O `Info.plist` já libera http puro (ver
"Build"). Depois, rode `flutter run`.

## Testes

```powershell
flutter test
```

Os dublês de teste ficam em `test/support/`, incluindo `FakeApi`, um
backend falso em memória usado para rodar a suíte sem depender do backend
real.

## Build

No Android, o http puro só é permitido para os hosts listados em
`android/app/src/main/res/xml/network_security_config.xml` (o IP do servidor
antigo, `127.0.0.1` e `localhost`). Qualquer outro servidor precisa de https
ou de uma entrada nesse arquivo.

No iOS, `ios/Runner/Info.plist` define `NSAllowsArbitraryLoads` como
verdadeiro, o que libera http puro para qualquer host.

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
