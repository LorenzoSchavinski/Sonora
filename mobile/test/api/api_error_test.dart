import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/api_error.dart';

void main() {
  test('a pending proposal detail carries the proposal', () {
    final error = ApiError.fromResponse(
      409,
      jsonEncode({
        'detail': {
          'pending_proposal': {'id': 7, 'summary': 'add “drill” to less of.'},
        },
      }),
    );

    expect(error.status, 409);
    expect(error.message, isNull);
    expect(error.pendingProposal?.id, 7);
    expect(error.pendingProposal?.summary, 'add “drill” to less of.');
  });

  test('a code/message detail carries both, and terms when present', () {
    final error = ApiError.fromResponse(
      409,
      jsonEncode({
        'detail': {
          'code': 'version_conflict',
          'message': 'Profile was updated elsewhere.',
        },
      }),
    );

    expect(error.status, 409);
    expect(error.code, 'version_conflict');
    expect(error.message, 'Profile was updated elsewhere.');
    expect(error.pendingProposal, isNull);
    expect(error.terms, isNull);

    final unknownTerms = ApiError.fromResponse(
      422,
      jsonEncode({
        'detail': {
          'code': 'unknown_terms',
          'message': 'Some terms are not in the vocabulary.',
          'terms': ['seapunk', 'theremin'],
        },
      }),
    );

    expect(unknownTerms.code, 'unknown_terms');
    expect(unknownTerms.terms, ['seapunk', 'theremin']);
  });

  test('a body that is not json still yields an error', () {
    final error = ApiError.fromResponse(500, '<html>gateway</html>');

    expect(error.status, 500);
    expect(error.message, isNull);
  });
}
