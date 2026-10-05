import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:sonora/api/api_error.dart';
import 'package:sonora/api/http_api.dart';
import 'package:sonora/api/models/library.dart';
import 'package:sonora/api/session_store.dart';

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  test(
    'a transport failure surfaces as an offline ApiError, not a raw exception',
    () async {
      final client = MockClient(
        (request) async => throw const SocketException('unreachable'),
      );
      final api = HttpSonoraApi('http://test', client, SessionStore());

      await expectLater(api.me(), throwsA(_ofKind(ApiErrorKind.offline)));
    },
  );

  test(
    'a 401 on a non-auth route clears the stored token and fires onUnauthenticated',
    () async {
      var calls = 0;
      final client = MockClient((request) async => http.Response('{}', 401));
      final session = SessionStore();
      await session.write('tok123');
      final api = HttpSonoraApi(
        'http://test',
        client,
        session,
        onUnauthenticated: () => calls++,
      );

      await expectLater(
        api.me(),
        throwsA(_ofKind(ApiErrorKind.unauthenticated)),
      );
      expect(await session.read(), isNull);
      expect(calls, 1);
    },
  );

  test('a 401 from a stale token does not clear a newer sign-in', () async {
    var calls = 0;
    final pending = Completer<http.Response>();
    final client = MockClient((request) => pending.future);
    final session = SessionStore();
    await session.write('old-token');
    final api = HttpSonoraApi(
      'http://test',
      client,
      session,
      onUnauthenticated: () => calls++,
    );

    final request = api.me();
    // A newer sign-in lands while the old token's request is still in flight.
    await session.write('new-token');
    pending.complete(http.Response('{}', 401));
    await expectLater(request, throwsA(isA<ApiError>()));

    expect(await session.read(), 'new-token');
    expect(calls, 0);
  });

  test('login stores the token and returns the user it fetches', () async {
    final client = MockClient((request) async {
      if (request.url.path == '/api/auth/login') {
        return http.Response(jsonEncode({'token': 'tok123'}), 200);
      }
      expect(request.headers['authorization'], 'Bearer tok123');
      return http.Response(
        jsonEncode({'user_id': '1', 'email': 'a@b.com'}),
        200,
      );
    });
    final session = SessionStore();
    final api = HttpSonoraApi('http://test', client, session);

    final user = await api.login('a@b.com', 'password1');

    expect(user.email, 'a@b.com');
    expect(await session.read(), 'tok123');
  });

  test('a library query with & and spaces reaches the server intact', () async {
    late Uri url;
    final client = MockClient((request) async {
      url = request.url;
      return http.Response(jsonEncode({'items': [], 'next_cursor': null}), 200);
    });
    final api = HttpSonoraApi('http://test', client, SessionStore());

    await api.listLibrary(
      filter: LibraryFilter.liked,
      query: 'simon & garfunkel #1',
      cursor: 40,
    );

    expect(url.path, '/api/library');
    expect(url.queryParameters, {
      'filter': 'liked',
      'q': 'simon & garfunkel #1',
      'cursor': '40',
    });
  });

  test(
    'a library response that does not match the model is an ApiError',
    () async {
      final client = MockClient(
        (request) async => http.Response(jsonEncode({'items': 'oops'}), 200),
      );
      final api = HttpSonoraApi('http://test', client, SessionStore());

      await expectLater(
        api.listLibrary(filter: LibraryFilter.liked),
        throwsA(_ofKind(ApiErrorKind.server)),
      );
    },
  );
}

/// A client-side failure carries the kind and no message: the copy is localized
/// where it is rendered.
Matcher _ofKind(ApiErrorKind kind) => isA<ApiError>()
    .having((error) => error.kind, 'kind', kind)
    .having((error) => error.message, 'message', isNull);
