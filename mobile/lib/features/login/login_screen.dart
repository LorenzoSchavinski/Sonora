import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../api/api_error.dart';
import '../../app/theme/tokens.dart';
import '../../app/theme/typography.dart';
import '../../l10n/error_text.dart';
import '../../l10n/generated/app_localizations.dart';
import '../../state/auth_controller.dart';
import '../../widgets/brand/signature.dart';
import '../../widgets/brand/wordmark.dart';
import '../../widgets/buttons/link_button.dart';
import '../../widgets/buttons/primary_button.dart';
import '../../widgets/fields/inline_error.dart';
import '../../widgets/fields/pill_field.dart';
import '../../widgets/layout/screen_header.dart';
import '../../widgets/motion/rise_in.dart';

/// Mirrors the backend's registration rule.
const int _minPasswordLength = 8;

enum _Mode { signIn, register }

class LoginScreen extends ConsumerStatefulWidget {
  const LoginScreen({super.key});

  @override
  ConsumerState<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends ConsumerState<LoginScreen> {
  late final TextEditingController _email = TextEditingController(
    text: ref.read(authProvider).value?.email ?? '',
  );
  final TextEditingController _password = TextEditingController();
  final TextEditingController _confirm = TextEditingController();
  _Mode _mode = _Mode.signIn;
  String? _emailError;
  String? _passwordError;
  String? _confirmError;
  String? _formError;
  bool _busy = false;

  bool get _registering => _mode == _Mode.register;

  @override
  void dispose() {
    _email.dispose();
    _password.dispose();
    _confirm.dispose();
    super.dispose();
  }

  void _switchMode() => setState(() {
    _mode = _registering ? _Mode.signIn : _Mode.register;
    _emailError = null;
    _passwordError = null;
    _confirmError = null;
    _formError = null;
  });

  Future<void> _submit() async {
    final text = AppText.of(context);
    final password = _password.text;
    final passwordError = password.length < _minPasswordLength
        ? text.shortPasswordError
        : null;
    final confirmError = _registering && _confirm.text != password
        ? text.passwordMismatchError
        : null;
    setState(() {
      _emailError = null;
      _formError = null;
      _passwordError = passwordError;
      _confirmError = confirmError;
    });
    if (passwordError != null || confirmError != null) return;
    FocusScope.of(context).unfocus();
    setState(() => _busy = true);
    final auth = ref.read(authProvider.notifier);
    final email = _email.text.trim();
    String? emailError;
    String? formError;
    bool succeeded = false;
    try {
      await (_registering
          ? auth.register(email, password)
          : auth.signIn(email, password));
      succeeded = true;
    } on InvalidEmail {
      emailError = text.invalidEmailError;
    } on ApiError catch (error) {
      formError = _serverError(text, error);
    }
    if (!mounted) return;
    setState(() {
      // Stays busy on success so a slow router redirect can't be double-tapped.
      _busy = succeeded;
      _emailError = emailError;
      _formError = formError;
    });
    // Navigation is the router's job: it redirects once the profile it
    // invalidated on sign-in resolves, staying on this screen until then.
  }

  String _serverError(AppText text, ApiError error) => switch (error.code) {
    'invalid_credentials' => text.wrongCredentialsError,
    'email_registered' => text.emailRegisteredError,
    'weak_password' => text.shortPasswordError,
    _ => clientErrorText(text, error.kind) ?? text.genericErrorMessage,
  };

  @override
  Widget build(BuildContext context) {
    final colors = context.colors;
    final text = AppText.of(context);
    return Scaffold(
      body: Padding(
        padding: EdgeInsets.only(
          top: SonoraSpacing.screenPadding(context).top,
          bottom: SonoraSpacing.screenPadding(context).bottom,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: const EdgeInsets.symmetric(
                horizontal: SonoraSpacing.gutter,
              ),
              child: RiseIn(
                index: 0,
                child: ScreenHeader(
                  onBack: () => context.go('/welcome'),
                  title: const Wordmark(),
                  trailing: const Signature(),
                ),
              ),
            ),
            Expanded(
              child: SingleChildScrollView(
                padding: const EdgeInsets.symmetric(
                  horizontal: SonoraSpacing.gutter,
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    RiseIn(
                      index: 2,
                      child: Padding(
                        padding: const EdgeInsets.only(top: 56),
                        child: Text(
                          _registering
                              ? text.createAccountHeadline
                              : text.loginHeadline,
                          style: SonoraText.loginHeadline.copyWith(
                            color: colors.ink,
                          ),
                        ),
                      ),
                    ),
                    RiseIn(
                      index: 3,
                      child: Padding(
                        padding: const EdgeInsets.fromLTRB(0, 6, 0, 24),
                        child: Text(
                          _registering
                              ? text.createAccountSubtitle
                              : text.loginSubtitle,
                          style: SonoraText.body.copyWith(
                            fontSize: 19,
                            color: colors.textStrong,
                          ),
                        ),
                      ),
                    ),
                    RiseIn(
                      index: 4,
                      child: PillField(
                        label: text.emailLabel,
                        controller: _email,
                        placeholder: text.emailPlaceholder,
                        keyboardType: TextInputType.emailAddress,
                        error: _emailError,
                      ),
                    ),
                    const SizedBox(height: SonoraSpacing.s24),
                    RiseIn(
                      index: 5,
                      child: PillField(
                        label: text.passwordLabel,
                        controller: _password,
                        placeholder: text.passwordPlaceholder,
                        password: true,
                        error: _passwordError,
                        onSubmitted: _registering ? null : (_) => _submit(),
                      ),
                    ),
                    // Appears on a mode switch, so it is outside the entrance stagger.
                    if (_registering) ...[
                      const SizedBox(height: SonoraSpacing.s24),
                      PillField(
                        label: text.confirmPasswordLabel,
                        controller: _confirm,
                        placeholder: text.confirmPasswordPlaceholder,
                        password: true,
                        error: _confirmError,
                        onSubmitted: (_) => _submit(),
                      ),
                    ],
                    if (_formError case final message?) InlineError(message),
                    const SizedBox(height: SonoraSpacing.s24),
                    RiseIn(
                      index: 6,
                      child: PrimaryButton(
                        label: _registering
                            ? text.createAccountLabel
                            : text.signInLabel,
                        trailingArrow: true,
                        busy: _busy,
                        onPressed: _submit,
                      ),
                    ),
                    const SizedBox(height: SonoraSpacing.s24),
                    RiseIn(
                      index: 7,
                      child: Center(
                        child: LinkButton(
                          label: _registering
                              ? text.switchToSignInLink
                              : text.switchToRegisterLink,
                          onPressed: _switchMode,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
