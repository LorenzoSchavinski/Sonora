import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:http/http.dart' as http;

import '../api/http_api.dart';
import '../api/session_store.dart';
import '../api/sonora_api.dart';
import '../app/app_config.dart';

final sessionStoreProvider = Provider((_) => SessionStore());

/// Ticks each time a signed-in call answers 401 and the api drops its token.
final tokenRejectionsProvider = NotifierProvider<TokenRejections, int>(
  TokenRejections.new,
);

class TokenRejections extends Notifier<int> {
  @override
  int build() => 0;

  void record() => state++;
}

final apiProvider = Provider<SonoraApi>((ref) {
  if (kDebugMode) debugPrint('sonora api: http $apiBaseUrl');
  final client = http.Client();
  ref.onDispose(client.close);
  return HttpSonoraApi(
    apiBaseUrl,
    client,
    ref.read(sessionStoreProvider),
    onUnauthenticated: () =>
        ref.read(tokenRejectionsProvider.notifier).record(),
  );
});
