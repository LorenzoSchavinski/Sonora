/// The strings of a JSON list; a missing or non-list value reads as empty.
List<String> stringList(Object? value) => value is List
    ? value.whereType<String>().toList(growable: false)
    : const [];
