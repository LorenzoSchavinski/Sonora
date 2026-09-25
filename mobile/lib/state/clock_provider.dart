import 'package:flutter_riverpod/flutter_riverpod.dart';

typedef Clock = DateTime Function();

/// Injected so tests can override it and read deterministic stamps.
final clockProvider = Provider<Clock>((ref) => DateTime.now);
