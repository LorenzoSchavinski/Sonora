import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../../l10n/generated/app_localizations.dart';
import '../../../state/auth_controller.dart';
import '../../../widgets/icons/icons.dart';
import 'settings_row.dart';

/// Settings row dropping the session and returning to login.
class LogoutRow extends ConsumerWidget {
  const LogoutRow({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return SettingsRow(
      glyph: SonoraGlyph.arrow,
      label: AppText.of(context).logoutLabel,
      onTap: () async {
        final router = GoRouter.of(context);
        await ref.read(authProvider.notifier).logout();
        router.go('/login');
      },
    );
  }
}
