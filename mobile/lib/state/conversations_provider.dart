import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../api/models/conversation.dart';
import 'api_provider.dart';

/// The history list, invalidated by the screen whenever the menu opens.
final conversationsProvider = FutureProvider<List<ConversationSummary>>(
  (ref) => ref.watch(apiProvider).listConversations(),
);
