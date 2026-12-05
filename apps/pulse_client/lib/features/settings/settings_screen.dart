import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/auth/auth_controller.dart';
import '../../core/network/car_mode.dart';
import '../car/car_cabin.dart';
import '../conversation/conversation_controller.dart';
import '../memory/memory_controller.dart';
import 'settings_controller.dart';

/// Settings: the person's data and their session.
///
/// Reached from the menu on the conversation screen. It is where a person takes
/// their data with them, deletes it, or signs out -- and, for demos, turns on
/// the car mode that shows a simulated cabin.
class SettingsScreen extends ConsumerStatefulWidget {
  const SettingsScreen({super.key});

  @override
  ConsumerState<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends ConsumerState<SettingsScreen> {
  Future<bool> _confirm({
    required String title,
    required String body,
    required String keepLabel,
    required String actionLabel,
  }) async {
    final bool? answer = await showDialog<bool>(
      context: context,
      builder: (BuildContext context) => AlertDialog(
        title: Text(title),
        content: Text(body),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: Text(keepLabel),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            child: Text(actionLabel),
          ),
        ],
      ),
    );
    return answer == true && mounted;
  }

  /// Shows what the controller reported: its sentence, or why it failed.
  void _report(String? message) {
    final String? shown =
        message ?? ref.read(settingsControllerProvider).errorMessage;
    if (shown == null || !mounted) {
      return;
    }
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(shown)));
    ref.read(settingsControllerProvider.notifier).clearError();
  }

  Future<void> _export() async {
    _report(await ref.read(settingsControllerProvider.notifier).exportData());
  }

  Future<void> _deleteConversations() async {
    final bool go = await _confirm(
      title: 'Delete all conversations?',
      body: 'Every conversation and everything said in it is removed. '
          "This can't be undone. Your memories are not affected.",
      keepLabel: 'Keep them',
      actionLabel: 'Delete conversations',
    );
    if (!go) {
      return;
    }
    final String? message = await ref
        .read(settingsControllerProvider.notifier)
        .deleteConversations();
    if (message != null) {
      // The open chat still holds the deleted conversation; start clean.
      ref.invalidate(conversationControllerProvider);
    }
    _report(message);
  }

  Future<void> _deleteMemories() async {
    final bool go = await _confirm(
      title: 'Delete every memory?',
      body: "Pulse forgets everything it remembered about you. "
          "This can't be undone.",
      keepLabel: 'Keep them',
      actionLabel: 'Delete memories',
    );
    if (!go) {
      return;
    }
    final String? message =
        await ref.read(settingsControllerProvider.notifier).deleteMemories();
    if (message != null) {
      ref.invalidate(memoryCenterControllerProvider);
    }
    _report(message);
  }

  Future<void> _signOut() async {
    final bool go = await _confirm(
      title: 'Sign out?',
      body: "You'll need to sign in again to use Pulse.",
      keepLabel: 'Stay signed in',
      actionLabel: 'Sign out',
    );
    if (!go) {
      return;
    }
    // The gate at the root swaps this whole screen for the sign-in screen once
    // the session ends, so nothing needs to be popped here.
    await ref.read(authControllerProvider.notifier).signOut();
  }

  Future<void> _deleteAccount() async {
    final bool first = await _confirm(
      title: 'Delete your account?',
      body: 'Your account and everything Pulse holds about you is deleted: '
          'conversations, memories and sign-in. '
          "This can't be undone.",
      keepLabel: 'Keep my account',
      actionLabel: 'Continue',
    );
    if (!first) {
      return;
    }
    final bool second = await _confirm(
      title: 'Delete everything, for good?',
      body: "There's no way to get it back, and you'll be signed out.",
      keepLabel: 'Cancel',
      actionLabel: 'Delete my account',
    );
    if (!second) {
      return;
    }
    final String? message =
        await ref.read(settingsControllerProvider.notifier).deleteAccount();
    if (message == null) {
      _report(null);
      return;
    }
    // The account is gone; end the session here. Telling the sign-in service
    // may fail because the user no longer exists there, and that is fine: the
    // local session is cleared either way and the gate shows the sign-in.
    try {
      await ref.read(authControllerProvider.notifier).signOut();
    } catch (_) {
      // Nothing to recover: the person is already deleted.
    }
  }

  @override
  Widget build(BuildContext context) {
    final SettingsState state = ref.watch(settingsControllerProvider);
    final bool idle = !state.isBusy;

    return Scaffold(
      appBar: AppBar(title: const Text('Settings')),
      body: SafeArea(
        child: ListView(
          children: <Widget>[
            if (state.isBusy) const LinearProgressIndicator(),
            const _SectionHeader('Demo'),
            SwitchListTile(
              key: const Key('settings-car-mode'),
              secondary: const Icon(Icons.directions_car_outlined),
              title: const Text('Car mode (demo)'),
              subtitle: const Text(
                'Cabin commands like "22 degrees" or "heat my seat" show on a '
                'simulated car. Turns off when the app restarts.',
              ),
              value: ref.watch(carModeProvider),
              onChanged: (bool value) {
                ref
                    .read(carModeProvider.notifier)
                    .setEnabled(enabled: value);
                if (value) {
                  ref.read(carCabinProvider.notifier).reset();
                }
              },
            ),
            const Divider(),
            const _SectionHeader('Your data'),
            ListTile(
              key: const Key('settings-export'),
              leading: const Icon(Icons.download_outlined),
              title: const Text('Export my data'),
              subtitle: const Text(
                'A copy of your conversations, memories and permissions.',
              ),
              enabled: idle,
              onTap: _export,
            ),
            ListTile(
              key: const Key('settings-delete-conversations'),
              leading: const Icon(Icons.delete_outline),
              title: const Text('Delete all conversations'),
              enabled: idle,
              onTap: _deleteConversations,
            ),
            ListTile(
              key: const Key('settings-delete-memories'),
              leading: const Icon(Icons.delete_sweep_outlined),
              title: const Text('Delete all memories'),
              enabled: idle,
              onTap: _deleteMemories,
            ),
            const Divider(),
            const _SectionHeader('Account'),
            ListTile(
              key: const Key('settings-sign-out'),
              leading: const Icon(Icons.logout),
              title: const Text('Sign out'),
              enabled: idle,
              onTap: _signOut,
            ),
            ListTile(
              key: const Key('settings-delete-account'),
              leading: Icon(
                Icons.person_remove_outlined,
                color: Theme.of(context).colorScheme.error,
              ),
              title: Text(
                'Delete my account',
                style: TextStyle(color: Theme.of(context).colorScheme.error),
              ),
              subtitle: const Text(
                'Permanently deletes your account and all your data.',
              ),
              enabled: idle,
              onTap: _deleteAccount,
            ),
          ],
        ),
      ),
    );
  }
}

class _SectionHeader extends StatelessWidget {
  const _SectionHeader(this.label);

  final String label;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
        child: Text(
          label,
          style: Theme.of(context).textTheme.titleSmall,
        ),
      );
}
