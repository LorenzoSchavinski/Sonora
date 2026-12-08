import 'package:intl/intl.dart';

import '../../api/models/library.dart';
import '../../l10n/generated/app_localizations.dart';

typedef DateSection = ({String label, List<LibraryItem> items});

/// Groups newest first rows by local day: today, yesterday, the rest of the
/// last 7 days, then one section per calendar month.
List<DateSection> dateSections(
  List<LibraryItem> items,
  DateTime now,
  AppText text,
  String locale,
) {
  final today = DateTime(now.year, now.month, now.day);
  final yesterday = DateTime(now.year, now.month, now.day - 1);
  final weekStart = DateTime(now.year, now.month, now.day - 6);
  final month = DateFormat.yMMMM(locale);
  final sections = <DateSection>[];
  for (final item in items) {
    final local = item.createdAt.toLocal();
    final day = DateTime(local.year, local.month, local.day);
    final label = day == today
        ? text.librarySectionToday
        : day == yesterday
        ? text.librarySectionYesterday
        : day.isBefore(weekStart)
        ? month.format(day)
        : text.librarySectionThisWeek;
    if (sections.isNotEmpty && sections.last.label == label) {
      sections.last.items.add(item);
    } else {
      sections.add((label: label, items: [item]));
    }
  }
  return sections;
}
