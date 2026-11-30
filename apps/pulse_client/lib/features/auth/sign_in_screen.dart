import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/auth/auth_controller.dart';
import '../conversation/conversation_controller.dart';
import '../documents/document_controller.dart';
import '../memory/memory_controller.dart';
import '../permissions/permission_controller.dart';
import 'set_password_screen.dart';

/// Sign-in. Deliberately the smallest thing that works.
///
/// Email and password only: Pulse already uses Supabase for identity, and
/// adding social providers here would be new product scope rather than the
/// missing seam the audit found.
class SignInScreen extends ConsumerStatefulWidget {
  const SignInScreen({super.key});

  @override
  ConsumerState<SignInScreen> createState() => _SignInScreenState();
}

class _SignInScreenState extends ConsumerState<SignInScreen> {
  final TextEditingController _email = TextEditingController();
  final TextEditingController _password = TextEditingController();
  bool _creating = false;

  // The "forgot password" mode of this same screen. The gate that shows it sits
  // above the app's navigator, so a second screen could not be pushed.
  bool _forgot = false;
  bool _sending = false;
  String? _resetNotice;
  String? _resetProblem;

  @override
  void dispose() {
    _email.dispose();
    _password.dispose();
    super.dispose();
  }

  Future<void> _sendReset() async {
    setState(() {
      _sending = true;
      _resetNotice = null;
      _resetProblem = null;
    });
    final String? problem = await ref
        .read(authControllerProvider.notifier)
        .requestPasswordReset(_email.text);
    if (!mounted) {
      return;
    }
    setState(() {
      _sending = false;
      if (problem == null) {
        _resetNotice = "If there's an account for that address, a reset link "
            'is on its way. Open it on this phone.';
      } else {
        _resetProblem = problem;
      }
    });
  }

  void _leaveForgot() => setState(() {
        _forgot = false;
        _resetNotice = null;
        _resetProblem = null;
      });

  Future<void> _submit() async {
    final AuthController controller = ref.read(authControllerProvider.notifier);
    final String email = _email.text.trim();
    final String password = _password.text;

    if (email.isEmpty || password.isEmpty) {
      return;
    }

    if (_creating) {
      await controller.signUp(email: email, password: password);
    } else {
      await controller.signIn(email: email, password: password);
    }
  }

  @override
  Widget build(BuildContext context) {
    final AuthState state = ref.watch(authControllerProvider);

    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.symmetric(horizontal: 32),
            // One autofill group around both fields. `autofillHints` only
            // reaches the platform's password manager from inside a group,
            // and a group is also what lets one saved credential fill the
            // email and the password together rather than one at a time.
            child: AutofillGroup(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  Text(
                    'Pulse',
                    style: Theme.of(context).textTheme.headlineMedium,
                  ),
                  const SizedBox(height: 32),
                  TextField(
                    controller: _email,
                    enabled: !state.isBusy,
                    keyboardType: TextInputType.emailAddress,
                    autofillHints: const <String>[AutofillHints.email],
                    decoration: const InputDecoration(
                      labelText: 'Email',
                      border: OutlineInputBorder(),
                    ),
                  ),
                  if (!_forgot) ...<Widget>[
                    const SizedBox(height: 12),
                    TextField(
                      controller: _password,
                      enabled: !state.isBusy,
                      obscureText: true,
                      autofillHints: const <String>[AutofillHints.password],
                      onSubmitted: (_) => _submit(),
                      decoration: const InputDecoration(
                        labelText: 'Password',
                        border: OutlineInputBorder(),
                      ),
                    ),
                  ],
                  if (_forgot
                      ? (_resetProblem ?? _resetNotice) != null
                      : state.errorMessage != null) ...<Widget>[
                    const SizedBox(height: 12),
                    Semantics(
                      liveRegion: true,
                      child: Text(
                        _forgot
                            ? (_resetProblem ?? _resetNotice)!
                            : state.errorMessage!,
                        style: _forgot && _resetProblem == null
                            ? null
                            : TextStyle(
                                color: Theme.of(context).colorScheme.error,
                              ),
                      ),
                    ),
                  ],
                  const SizedBox(height: 20),
                  FilledButton(
                    key: const Key('primary-action'),
                    onPressed: _forgot
                        ? (_sending ? null : _sendReset)
                        : (state.isBusy ? null : _submit),
                    child: Text(
                      _forgot
                          ? (_sending ? 'Sending…' : 'Send reset link')
                          : (state.isBusy
                              ? 'Signing in…'
                              : (_creating ? 'Create account' : 'Sign in')),
                    ),
                  ),
                  if (_forgot)
                    TextButton(
                      key: const Key('back-to-sign-in'),
                      onPressed: _sending ? null : _leaveForgot,
                      child: const Text('Back to sign in'),
                    )
                  else ...<Widget>[
                    if (!_creating)
                      TextButton(
                        key: const Key('forgot-password'),
                        onPressed: state.isBusy
                            ? null
                            : () => setState(() => _forgot = true),
                        child: const Text('Forgot password?'),
                      ),
                    TextButton(
                      onPressed: state.isBusy
                          ? null
                          : () => setState(() => _creating = !_creating),
                      child: Text(
                        _creating
                            ? 'I already have an account'
                            : 'Create an account',
                      ),
                    ),
                  ],
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Shows the app when signed in, sign-in when not.
///
/// A gate rather than a route, so no screen can be reached by navigation
/// without a session. Every server route rejects an unauthenticated call
/// anyway; this stops the user meeting a wall of errors instead of a login box.
class AuthGate extends ConsumerWidget {
  const AuthGate({required this.child, super.key});

  final Widget child;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final AuthState state = ref.watch(authControllerProvider);

    // Whoever signs in next must not meet the last person's conversation,
    // memories or documents. These controllers outlive their screens, so when
    // the session ends, however it ends, they are dropped and rebuilt empty.
    ref.listen<AuthState>(authControllerProvider,
        (AuthState? previous, AuthState next) {
      if (previous?.phase == AuthPhase.signedIn &&
          next.phase != AuthPhase.signedIn) {
        ref.invalidate(conversationControllerProvider);
        ref.invalidate(documentsControllerProvider);
        ref.invalidate(memoryCenterControllerProvider);
        ref.invalidate(permissionCenterControllerProvider);
      }
    });

    return switch (state.phase) {
      AuthPhase.unknown => const Scaffold(
          body: Center(child: CircularProgressIndicator()),
        ),
      AuthPhase.signedIn => child,
      AuthPhase.recovering => const SetNewPasswordScreen(),
      _ => const SignInScreen(),
    };
  }
}
