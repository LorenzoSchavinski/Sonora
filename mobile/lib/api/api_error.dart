import 'dart:convert';

import 'models/proposal.dart';

/// What failed: the client-side kinds carry no server detail, so the render
/// site picks their copy from the kind.
enum ApiErrorKind { offline, server, unauthenticated }

class ApiError implements Exception {
  const ApiError(
    this.status,
    this.message, {
    this.kind = ApiErrorKind.server,
    this.pendingProposal,
    this.code,
    this.terms,
  });

  factory ApiError.fromResponse(int status, String body) {
    final kind = status == 401
        ? ApiErrorKind.unauthenticated
        : ApiErrorKind.server;
    final detail = _detail(body);
    if (detail is String) return ApiError(status, detail, kind: kind);
    if (detail is Map<String, dynamic>) {
      final pending = detail['pending_proposal'];
      if (pending is Map<String, dynamic>) {
        return ApiError(
          status,
          null,
          kind: kind,
          pendingProposal: Proposal.fromJson(pending),
        );
      }
      final message = detail['message'];
      final code = detail['code'];
      return ApiError(
        status,
        message is String ? message : null,
        kind: kind,
        code: code is String ? code : null,
        terms: _terms(detail['terms']),
      );
    }
    return ApiError(status, null, kind: kind);
  }

  final int status;

  /// Server-supplied detail; null when the response carried none, so the
  /// render site can fall back to localized copy.
  final String? message;
  final ApiErrorKind kind;
  final Proposal? pendingProposal;

  /// Server-supplied error code (e.g. `version_conflict`); null otherwise.
  final String? code;

  /// The terms an `unknown_terms` 422 rejected; null on every other error.
  final List<String>? terms;

  @override
  String toString() => message ?? 'api error $status';
}

List<String>? _terms(Object? value) => value is List
    ? value.whereType<String>().toList(growable: false)
    : null;

/// Error bodies are not contract bound: a non-JSON one carries no detail.
Object? _detail(String body) {
  if (body.isEmpty) return null;
  try {
    final decoded = jsonDecode(body);
    return decoded is Map<String, dynamic> ? decoded['detail'] : null;
  } on FormatException {
    return null;
  }
}
