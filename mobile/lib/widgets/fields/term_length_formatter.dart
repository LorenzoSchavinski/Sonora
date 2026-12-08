import 'package:flutter/services.dart';

import '../../app/input_limits.dart';

/// The backend refuses a taste term over [termMaxLength], so the field never holds one.
class TermLengthFormatter extends TextInputFormatter {
  const TermLengthFormatter();

  @override
  TextEditingValue formatEditUpdate(
    TextEditingValue oldValue,
    TextEditingValue newValue,
  ) {
    final tooLong = newValue.text
        .split(',')
        .any((term) => term.trim().length > termMaxLength);
    return tooLong ? oldValue : newValue;
  }
}
