import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'profile_controller.dart';

/// Whether the library's rewrite dialog was closed for the rewrite running now.
final rewriteDialogDismissedProvider =
    NotifierProvider<RewriteDialogDismissed, bool>(RewriteDialogDismissed.new);

class RewriteDialogDismissed extends Notifier<bool> {
  @override
  bool build() {
    // Every rewrite that starts shows the dialog again.
    ref.listen(
      profileProvider.select((state) => state.valueOrNull?.rewriting ?? false),
      (_, rewriting) {
        if (rewriting) state = false;
      },
    );
    return false;
  }

  void dismiss() => state = true;
}
