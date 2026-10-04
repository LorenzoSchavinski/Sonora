import '../api/api_error.dart';
import 'generated/app_localizations.dart';

/// Copy for a client-side failure, which carries no server detail; null for a
/// server failure, whose caller owns the generic wording.
String? clientErrorText(AppText text, ApiErrorKind kind) => switch (kind) {
  ApiErrorKind.offline => text.errorOffline,
  ApiErrorKind.server => null,
  ApiErrorKind.unauthenticated => null,
};
