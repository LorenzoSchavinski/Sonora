import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../api/models/generation_job.dart';

/// What the setup screen handed over to build the profile from.
class GenerateRequest {
  const GenerateRequest(this.source, this.value);

  final GenerationSource source;
  final String value;
}

/// Read by /generating instead of navigation extra, so a mid-push router
/// refresh can't drop it.
final generateRequestProvider = StateProvider<GenerateRequest?>((_) => null);
