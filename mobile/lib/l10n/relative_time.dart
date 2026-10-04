import 'generated/app_localizations.dart';

/// Coarse "time ago" for the history list; anything past a day reads in days.
String timeAgo(AppText text, DateTime when, DateTime now) {
  final elapsed = now.difference(when);
  if (elapsed.inMinutes < 1) return text.timeJustNow;
  if (elapsed.inMinutes < 60) return text.timeMinutesAgo(elapsed.inMinutes);
  if (elapsed.inHours < 24) return text.timeHoursAgo(elapsed.inHours);
  return text.timeDaysAgo(elapsed.inDays);
}
