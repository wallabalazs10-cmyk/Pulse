import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../app/router.dart';
import '../../core/network/car_mode.dart';
import '../../platform/android/device_action_card.dart';
import '../../platform/android/device_action_flow.dart';
import '../../platform/android/device_actions.dart';
import '../car/car_cabin.dart';
import '../interpreter/interpreter_launch.dart';
import '../orb/orb_state.dart';
import 'voice_controller.dart';
import 'voice_state.dart';

/// The voice screen.
///
/// Deliberately plain. Its job is to make the voice path usable and legible --
/// what Pulse is doing, what it heard, what it answered, and what went wrong --
/// not to be the finished product surface. The Orb, the motion system and the
/// design language arrive with their own task.
class VoiceScreen extends ConsumerStatefulWidget {
  const VoiceScreen({this.autoStart = false, super.key});

  /// Route argument the assistant entry (M12.1) passes: the person already
  /// asked to talk by long-pressing Home, so the screen starts listening
  /// without a second tap.
  static const String assistArgument = 'assist';

  /// Start listening as soon as the screen is up.
  final bool autoStart;

  @override
  ConsumerState<VoiceScreen> createState() => _VoiceScreenState();
}

class _VoiceScreenState extends ConsumerState<VoiceScreen> {
  /// Leave the voice screen for the conversation screen, which has the text
  /// field and everything that goes with typing (the permission banner, the
  /// confirmation card, retry). The voice session is released on the way out:
  /// the controller is `autoDispose`, so closing this route closes the
  /// microphone, the player and the socket.
  void _typeInstead(BuildContext context) {
    Navigator.of(context).popUntil((Route<dynamic> route) => route.isFirst);
  }

  @override
  void initState() {
    super.initState();
    if (widget.autoStart) {
      // After the first frame: the controller is read through the tree, and
      // a provider must not be touched while the tree is still being built.
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) {
          unawaited(ref.read(voiceControllerProvider.notifier).start());
        }
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final VoiceState state = ref.watch(voiceControllerProvider);
    final VoiceController controller =
        ref.read(voiceControllerProvider.notifier);

    // "Start the interpreter" (M13.3): the voice session is already closed by
    // the controller. The interpreter takes this screen's place, so nothing
    // under it is left holding the microphone, and the launch is forgotten.
    ref.listen<InterpreterLaunch?>(
      voiceControllerProvider.select((VoiceState s) => s.interpreterLaunch),
      (InterpreterLaunch? previous, InterpreterLaunch? launch) {
        if (launch == null) {
          return;
        }
        controller.clearInterpreterLaunch();
        unawaited(
          Navigator.of(context).pushReplacementNamed(
            AppRoutes.interpreter,
            arguments: launch,
          ),
        );
      },
    );

    return Scaffold(
      appBar: AppBar(
        title: const Text('Voice'),
        actions: <Widget>[
          IconButton(
            key: const Key('voice-type-instead-action'),
            tooltip: 'Type instead',
            icon: const Icon(Icons.keyboard),
            onPressed: () => _typeInstead(context),
          ),
          IconButton(
            tooltip: 'Interpreter',
            icon: const Icon(Icons.translate),
            onPressed: () =>
                Navigator.of(context).pushNamed(AppRoutes.interpreter),
          ),
        ],
      ),
      body: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            _StatusLine(state: state),
            if (ref.watch(carModeProvider)) const CarPanel(),
            const SizedBox(height: 24),
            if (state.pendingAction != null)
              DeviceActionCard(
                pending: state.pendingAction!,
                onConfirm: (ContactMatch? choice) =>
                    unawaited(controller.confirmPendingAction(choice: choice)),
                onCancel: controller.cancelPendingAction,
                onPlace: (ReminderDestination destination) =>
                    unawaited(controller.placePendingReminder(destination)),
                // Voice can offer "Allow once" only: it has no way to save
                // "Always allow", which the text chat does.
                allowAlways: false,
                onReadCalendar: ({required bool always}) =>
                    unawaited(controller.allowPendingCalendar()),
              ),
            if (state.errorMessage != null)
              _Message(
                text: state.errorMessage!,
                tone: Theme.of(context).colorScheme.error,
                onDismiss: controller.clearError,
              ),
            Expanded(
              child: SingleChildScrollView(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    _Section(
                      label: 'You said',
                      // The partial is shown while speaking and replaced by
                      // the final one, which is what actually became a turn.
                      text: state.finalTranscript.isNotEmpty
                          ? state.finalTranscript
                          : state.partialTranscript,
                      provisional: state.finalTranscript.isEmpty,
                    ),
                    const SizedBox(height: 16),
                    _Section(label: 'Pulse said', text: state.replyText),
                  ],
                ),
              ),
            ),
            const SizedBox(height: 16),
            _Controls(state: state, controller: controller),
            const SizedBox(height: 8),
            TextButton.icon(
              key: const Key('voice-type-instead'),
              onPressed: () => _typeInstead(context),
              icon: const Icon(Icons.keyboard),
              label: const Text('Type instead'),
            ),
          ],
        ),
      ),
    );
  }
}

class _StatusLine extends StatelessWidget {
  const _StatusLine({required this.state});

  final VoiceState state;

  @override
  Widget build(BuildContext context) {
    // The Orb's own semantics, so the voice screen and the Orb never describe
    // the same state in two different ways.
    return Semantics(
      liveRegion: true,
      label: OrbSemantics.label(state.orbState),
      child: Row(
        children: <Widget>[
          Icon(_icon(state.phase)),
          const SizedBox(width: 12),
          Text(
            _label(state.phase),
            style: Theme.of(context).textTheme.titleMedium,
          ),
        ],
      ),
    );
  }

  IconData _icon(VoicePhase phase) => switch (phase) {
        VoicePhase.idle => Icons.mic_none,
        VoicePhase.connecting => Icons.sync,
        VoicePhase.listening => Icons.mic,
        VoicePhase.processing => Icons.psychology_alt,
        VoicePhase.speaking => Icons.volume_up,
        VoicePhase.interrupted => Icons.pause_circle_outline,
        VoicePhase.permissionDenied => Icons.mic_off,
        VoicePhase.error => Icons.error_outline,
      };

  String _label(VoicePhase phase) => switch (phase) {
        VoicePhase.idle => 'Ready',
        VoicePhase.connecting => 'Connecting',
        VoicePhase.listening => 'Listening',
        VoicePhase.processing => 'Thinking',
        VoicePhase.speaking => 'Speaking',
        VoicePhase.interrupted => 'Stopped',
        VoicePhase.permissionDenied => 'Microphone not allowed',
        VoicePhase.error => 'Something went wrong',
      };
}

class _Section extends StatelessWidget {
  const _Section({
    required this.label,
    required this.text,
    this.provisional = false,
  });

  final String label;
  final String text;
  final bool provisional;

  @override
  Widget build(BuildContext context) {
    final ThemeData theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Text(label, style: theme.textTheme.labelMedium),
        const SizedBox(height: 4),
        Text(
          text.isEmpty ? '—' : text,
          style: theme.textTheme.bodyLarge?.copyWith(
            // A revisable guess is rendered as one, for the same reason the
            // server never hands a partial transcript to the Brain.
            fontStyle: provisional ? FontStyle.italic : FontStyle.normal,
          ),
        ),
      ],
    );
  }
}

class _Message extends StatelessWidget {
  const _Message({
    required this.text,
    required this.tone,
    required this.onDismiss,
  });

  final String text;
  final Color tone;
  final VoidCallback onDismiss;

  @override
  Widget build(BuildContext context) => Row(
        children: <Widget>[
          Expanded(child: Text(text, style: TextStyle(color: tone))),
          TextButton(onPressed: onDismiss, child: const Text('Dismiss')),
        ],
      );
}

class _Controls extends StatelessWidget {
  const _Controls({required this.state, required this.controller});

  final VoiceState state;
  final VoiceController controller;

  @override
  Widget build(BuildContext context) {
    if (!state.isActive) {
      return FilledButton.icon(
        onPressed: () => unawaited(controller.start()),
        icon: const Icon(Icons.mic),
        label: const Text('Start talking'),
      );
    }
    return Row(
      children: <Widget>[
        Expanded(
          child: OutlinedButton(
            onPressed: () => unawaited(controller.interrupt()),
            child: const Text('Interrupt'),
          ),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: FilledButton(
            onPressed: () => unawaited(controller.stop()),
            child: const Text('Stop'),
          ),
        ),
      ],
    );
  }
}
