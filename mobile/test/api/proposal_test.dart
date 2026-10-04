import 'package:flutter_test/flutter_test.dart';
import 'package:sonora/api/models/proposal.dart';

void main() {
  test('parses the display lines and every feature move', () {
    final proposal = Proposal.fromJson({
      'id': 12,
      'summary': '+ Core identity: pagode.\n- avoid: Pagode',
      'added': ['Core identity: pagode.'],
      'removed': ['Avoids: pagode.'],
      'features': {
        'genres': {
          'add': ['pagode'],
          'remove': <String>[],
        },
        'artists_core': {
          'add': ['zeca pagodinho'],
          'remove': <String>[],
        },
        'instruments': {
          'add': <String>[],
          'remove': ['synths'],
        },
        'avoid': {
          'add': <String>[],
          'remove': ['Pagode'],
        },
      },
    });

    expect(proposal.id, 12);
    expect(proposal.added, ['Core identity: pagode.']);
    expect(proposal.removed, ['Avoids: pagode.']);
    expect(proposal.moves('genres').add, ['pagode']);
    expect(proposal.moves('artists_core').add, ['zeca pagodinho']);
    expect(proposal.moves('instruments').remove, ['synths']);
    expect(proposal.moves('avoid').remove, ['Pagode']);
    expect(proposal.hasDiff, isTrue);

    // A partial feature map fills the other lists in.
    final partial = Proposal.fromJson({
      'id': 4,
      'summary': '+ genres: forró',
      'features': {
        'genres': {
          'add': ['forró'],
        },
      },
    });

    expect(partial.features.keys, featureLists);
    expect(partial.moves('genres').add, ['forró']);
    expect(partial.moves('avoid').isEmpty, isTrue);
    expect(partial.hasDiff, isTrue);

    // Missing keys parse as an empty diff.
    final empty = Proposal.fromJson({'id': 3, 'summary': 'nothing moves'});

    expect(empty.added, isEmpty);
    expect(empty.removed, isEmpty);
    for (final list in featureLists) {
      expect(empty.moves(list).isEmpty, isTrue);
    }
    expect(empty.hasDiff, isFalse);
  });
}
