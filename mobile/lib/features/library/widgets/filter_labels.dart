import '../../../api/models/library.dart';
import '../../../l10n/generated/app_localizations.dart';
import '../../../widgets/icons/icons.dart';

String filterLabel(AppText text, LibraryFilter filter) => switch (filter) {
  LibraryFilter.all => text.libraryFilterAll,
  LibraryFilter.liked => text.libraryFilterLiked,
  LibraryFilter.disliked => text.libraryFilterDisliked,
};

SonoraGlyph filterGlyph(LibraryFilter filter) => switch (filter) {
  LibraryFilter.all => SonoraGlyph.noteSingle,
  LibraryFilter.liked => SonoraGlyph.like,
  LibraryFilter.disliked => SonoraGlyph.dislike,
};
