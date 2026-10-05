import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

import 'api_error.dart';
import 'models/auth_user.dart';
import 'models/chat_reply.dart';
import 'models/conversation.dart';
import 'models/generation_job.dart';
import 'models/library.dart';
import 'models/profile.dart';
import 'models/proposal.dart';
import 'models/recommendation.dart';
import 'models/rewrite.dart';
import 'models/turn_stage.dart';
import 'session_store.dart';
import 'sonora_api.dart';

class HttpSonoraApi implements SonoraApi {
  HttpSonoraApi(
    this._baseUrl,
    this._client,
    this._session, {
    this.onUnauthenticated,
  });

  final String _baseUrl;
  final http.Client _client;
  final SessionStore _session;

  /// Called when a signed-in route answers 401, so the app can leave the
  /// signed-in shell.
  final void Function()? onUnauthenticated;

  @override
  Future<AuthUser> register(String email, String password) async {
    await _send('POST', '/api/auth/register', {
      'email': email,
      'password': password,
    });
    return login(email, password);
  }

  @override
  Future<AuthUser> login(String email, String password) async {
    final token = await _decode(
      _send('POST', '/api/auth/login', {'email': email, 'password': password}),
      (json) => json['token'] as String,
    );
    await _session.write(token);
    return authMe();
  }

  @override
  Future<void> logout() async {
    try {
      await _send('POST', '/api/auth/logout');
    } on ApiError {
      // The local token clears either way, even if the server call failed.
    }
    await _session.clear();
  }

  @override
  Future<AuthUser> authMe() async =>
      _decode(_send('GET', '/api/auth/me'), AuthUser.fromJson);

  @override
  Future<MeResult> me() async {
    final Map<String, dynamic> json;
    try {
      json = await _send('GET', '/api/profile/me');
    } on ApiError catch (error) {
      if (error.status == 404) return const MeResult();
      rethrow;
    }
    return _parse(() {
      final pending = json['pending_proposal'];
      return MeResult(
        profile: Profile.fromJson(json),
        pendingProposal: pending is Map<String, dynamic>
            ? Proposal.fromJson(pending)
            : null,
      );
    });
  }

  // `language` is the backend's "en" / "pt-BR" code; absent, the backend
  // defaults to "en".
  @override
  Future<String> startGeneration(
    GenerationSource source,
    String value, {
    String? language,
  }) async {
    final (path, field) = switch (source) {
      GenerationSource.description => (
        '/api/profile/generate-from-text',
        'description',
      ),
      GenerationSource.playlist => (
        '/api/profile/generate-from-playlist',
        'url',
      ),
    };
    return _decode(
      _send('POST', path, {field: value, 'language': ?language}),
      (json) => json['job_id'] as String,
    );
  }

  @override
  Future<GenerationJob> getJob(String jobId) async =>
      _decode(_send('GET', '/api/profile/jobs/$jobId'), GenerationJob.fromJson);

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
    return _decode(
      _send('POST', '/api/profile/edit', {
        'display_text': ?displayText,
        'preferred_catalog': ?preferredCatalog,
        'language': ?language,
        'genres': ?genres,
        'instruments': ?instruments,
        'artists_core': ?artistsCore,
        'avoid': ?avoid,
        'expected_version': ?expectedVersion,
      }),
      (json) => EditResult(
        profile: Profile.fromJson(json),
        rewrite: RewriteFields.fromJson(json),
      ),
    );
  }

  @override
  Future<ConfirmResult> confirm(
    int id, {
    required bool accept,
    EditedValues? edited,
  }) async => _decode(
    _send('POST', '/api/profile/confirm', {
      'proposal_id': id,
      'accept': accept,
      'edited': ?edited?.toJson(),
    }),
    ConfirmResult.fromJson,
  );

  @override
  Future<RewriteFields> feedback({
    required int conversationId,
    required String source,
    required String sourceId,
    required Sentiment sentiment,
  }) async => _decode(
    _send('POST', '/api/feedback', {
      'conversation_id': conversationId,
      'source': source,
      'source_id': sourceId,
      'sentiment': sentiment.name,
    }),
    RewriteFields.fromJson,
  );

  @override
  Future<VerdictResult> recommendationFeedback(
    int recommendationId,
    Sentiment sentiment,
  ) async => _decode(
    _send('PUT', '/api/feedback/$recommendationId', {
      'sentiment': sentiment.name,
    }),
    VerdictResult.fromJson,
  );

  // Built through Uri, so a query holding `&`, `#` or `%` stays one parameter.
  @override
  Future<LibraryPage> listLibrary({
    required LibraryFilter filter,
    String query = '',
    int? cursor,
  }) async => _decode(
    _send(
      'GET',
      Uri(
        path: '/api/library',
        queryParameters: {
          'filter': filter.name,
          if (query.isNotEmpty) 'q': query,
          'cursor': ?cursor?.toString(),
        },
      ).toString(),
    ),
    LibraryPage.fromJson,
  );

  @override
  Future<ConversationSummary> createConversation() async => _decode(
    _send('POST', '/api/conversations'),
    ConversationSummary.fromJson,
  );

  @override
  Future<List<ConversationSummary>> listConversations() async {
    final json = await _sendJson('GET', '/api/conversations');
    return _parse(
      () => [
        for (final item in json as List)
          ConversationSummary.fromJson(item as Map<String, dynamic>),
      ],
    );
  }

  @override
  Future<ConversationTranscript> getConversation(int id) async => _decode(
    _send('GET', '/api/conversations/$id'),
    ConversationTranscript.fromJson,
  );

  @override
  Future<ChatReply> recommend(
    String message,
    int conversationId, {
    int? limit,
  }) async => _decode(
    _send('POST', '/api/recommendations', {
      'message': message,
      'conversation_id': conversationId,
      'limit': ?limit,
    }),
    ChatReply.fromJson,
  );

  @override
  Future<TurnStage?> turnProgress(int conversationId) async => _decode(
    _send(
      'GET',
      '/api/recommendations/progress?conversation_id=$conversationId',
    ),
    turnStageFromJson,
  );

  Future<Map<String, dynamic>> _send(
    String method,
    String path, [
    Map<String, dynamic>? body,
  ]) async {
    final json = await _sendJson(method, path, body);
    return _parse(() => json as Map<String, dynamic>);
  }

  Future<T> _decode<T>(
    Future<Map<String, dynamic>> response,
    T Function(Map<String, dynamic>) fromJson,
  ) async {
    final json = await response;
    return _parse(() => fromJson(json));
  }

  /// A body that does not match the model is a bad server response, never a raw cast or enum-lookup error.
  T _parse<T>(T Function() build) {
    try {
      return build();
    } on Error {
      throw const ApiError(0, null);
    }
  }

  /// The decoded body; every route but the conversation list answers an object.
  Future<Object?> _sendJson(
    String method,
    String path, [
    Map<String, dynamic>? body,
  ]) async {
    final request = http.Request(method, Uri.parse('$_baseUrl$path'))
      ..headers['accept'] = 'application/json';
    final token = await _session.read();
    if (token != null) request.headers['authorization'] = 'Bearer $token';
    if (body != null) {
      request.headers['content-type'] = 'application/json';
      request.body = jsonEncode(body);
    }
    final http.Response response;
    try {
      response = await _client.send(request).then(http.Response.fromStream);
    } on SocketException {
      throw const ApiError(0, null, kind: ApiErrorKind.offline);
    } on http.ClientException {
      throw const ApiError(0, null, kind: ApiErrorKind.offline);
    } on FormatException {
      throw const ApiError(0, null);
    }
    // FastAPI sends JSON without a charset, which http decodes as latin-1.
    final text = utf8.decode(response.bodyBytes);
    if (response.statusCode < 200 || response.statusCode >= 300) {
      final error = ApiError.fromResponse(response.statusCode, text);
      // Only the token this request actually used: a stale 401 racing behind
      // a newer sign-in must not sign that newer session out.
      if (response.statusCode == 401 &&
          !path.startsWith('/api/auth/') &&
          token != null &&
          await _session.read() == token) {
        await _session.clear();
        onUnauthenticated?.call();
      }
      throw error;
    }
    // A 204 (e.g. logout) has no body to decode.
    if (text.isEmpty) return <String, dynamic>{};
    try {
      return jsonDecode(text);
    } on FormatException {
      throw ApiError(response.statusCode, null);
    }
  }
}
