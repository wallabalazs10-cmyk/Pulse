import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/auth/auth_controller.dart';

/// Choosing a new password after following the reset link from the e-mail.
///
/// Shown by the gate while the session is in the "recovering" phase, instead of
/// the app: the link signs the person in, but they came to change a password,
/// not to carry on as if nothing happened. Saving ends the phase and signs them
/// in; cancelling signs them out again.
class SetNewPasswordScreen extends ConsumerStatefulWidget {
  const SetNewPasswordScreen({super.key});

  @override
  ConsumerState<SetNewPasswordScreen> createState() =>
      _SetNewPasswordScreenState();
}

class _SetNewPasswordScreenState extends ConsumerState<SetNewPasswordScreen> {
  final TextEditingController _password = TextEditingController();
  final TextEditingController _confirm = TextEditingController();
  bool _working = false;
  String? _problem;

  @override
  void dispose() {
    _password.dispose();
    _confirm.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    final String password = _password.text;
    if (password.isEmpty) {
      setState(() => _problem = 'Enter a new password.');
      return;
    }
    if (password != _confirm.text) {
      setState(() => _problem = "The two passwords don't match.");
      return;
    }
    setState(() {
      _working = true;
      _problem = null;
    });
    await ref.read(authControllerProvider.notifier).setNewPassword(password);
    // On success the gate has already replaced this screen.
    if (mounted) {
      setState(() => _working = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final AuthState state = ref.watch(authControllerProvider);
    final String? shown = _problem ?? state.errorMessage;

    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.symmetric(horizontal: 32),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                Text(
                  'Choose a new password',
                  style: Theme.of(context).textTheme.headlineSmall,
                ),
                const SizedBox(height: 24),
                TextField(
                  key: const Key('new-password'),
                  controller: _password,
                  enabled: !_working,
                  obscureText: true,
                  autofillHints: const <String>[AutofillHints.newPassword],
                  decoration: const InputDecoration(
                    labelText: 'New password',
                    border: OutlineInputBorder(),
                  ),
                ),
                const SizedBox(height: 12),
                TextField(
                  key: const Key('confirm-password'),
                  controller: _confirm,
                  enabled: !_working,
                  obscureText: true,
                  onSubmitted: (_) => _save(),
                  decoration: const InputDecoration(
                    labelText: 'Repeat the new password',
                    border: OutlineInputBorder(),
                  ),
                ),
                if (shown != null) ...<Widget>[
                  const SizedBox(height: 12),
                  Semantics(
                    liveRegion: true,
                    child: Text(
                      shown,
                      style: TextStyle(
                        color: Theme.of(context).colorScheme.error,
                      ),
                    ),
                  ),
                ],
                const SizedBox(height: 20),
                FilledButton(
                  key: const Key('save-password'),
                  onPressed: _working ? null : _save,
                  child: Text(_working ? 'Saving…' : 'Save password'),
                ),
                TextButton(
                  key: const Key('cancel-recovery'),
                  onPressed: _working
                      ? null
                      : () => ref.read(authControllerProvider.notifier).signOut(),
                  child: const Text('Cancel'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
