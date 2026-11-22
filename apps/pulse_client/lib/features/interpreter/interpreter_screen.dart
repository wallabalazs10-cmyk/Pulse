import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../orb/orb_state.dart';
import '../voice/voice_state.dart';
import 'interpreter_controller.dart';
import 'interpreter_languages.dart';
import 'interpreter_launch.dart';
import 'interpreter_state.dart';

/// The interpreter screen (M13).
///
/// Two people, one phone. The phone's owner picks their language and, if they
/// know it, the other person's; then each sentence is translated into the
/// other's language, shown, and -- with read-aloud on -- spoken. Like the voice
/// screen it is deliberately plain: the job is legibility, not polish.
class InterpreterScreen extends ConsumerStatefulWidget {
  const InterpreterScreen({this.launch, super.key});

  /// Set when the person asked for the interpreter by voice or by text
  /// (M13.3): the languages they named, and whether to start listening.
  final InterpreterLaunch? launch;

  @override
  ConsumerState<InterpreterScreen> createState() => _InterpreterScreenState();
}

class _InterpreterScreenState extends ConsumerState<InterpreterScreen> {
  @override
  void initState() {
    super.initState();
    final InterpreterLaunch? launch = widget.launch;
    if (launch != null) {
      // After the first frame: the controller is read through the tree, and a
      // provider must not be touched while the tree is still being built.
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (!mounted) {
          return;
        }
        final InterpreterController controller =
            ref.read(interpreterControllerProvider.notifier)
              ..useLanguagesOf(launch);
        if (launch.autoStart) {
          unawaited(controller.start());
        }
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final InterpreterState state = ref.watch(interpreterControllerProvider);
    final InterpreterController controller =
        ref.read(interpreterControllerProvider.notifier);

    return PopScope(
      // Leaving ends the session and drops the words with it, so a
      // conversation nobody has saved is asked about first.
      canPop: !(state.isActive && state.unsavedCount > 0),
      onPopInvokedWithResult: (bool didPop, Object? result) {
        if (!didPop) {
          unawaited(_confirmLeave(context, state, controller));
        }
      },
      child: _buildScaffold(context, state, controller),
    );
  }

  Widget _buildScaffold(
    BuildContext context,
    InterpreterState state,
    InterpreterController controller,
  ) {
    return Scaffold(
      appBar: AppBar(title: const Text('Interpreter')),
      body: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            _LanguageBar(state: state, controller: controller),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              title: const Text('Read translations aloud'),
              value: state.readAloud,
              onChanged: controller.setReadAloud,
            ),
            _StatusLine(phase: state.phase),
            if (state.errorMessage != null)
              _Message(
                text: state.errorMessage!,
                tone: Theme.of(context).colorScheme.error,
                onDismiss: controller.clearError,
              ),
            if (state.notice != null)
              Semantics(
                liveRegion: true,
                child: Text(
                  state.notice!,
                  style: Theme.of(context).textTheme.bodyMedium,
                ),
              ),
            const SizedBox(height: 8),
            Expanded(child: _Conversation(state: state)),
            const SizedBox(height: 8),
            _Controls(state: state, controller: controller),
          ],
        ),
      ),
    );
  }
}

class _LanguageBar extends StatelessWidget {
  const _LanguageBar({required this.state, required this.controller});

  final InterpreterState state;
  final InterpreterController controller;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: <Widget>[
        Expanded(
          child: _LanguagePicker(
            label: 'You speak',
            value: state.selfLanguage,
            // Changing it under a running conversation would silently turn
            // every direction around, so it is only offered between sessions.
            enabled: !state.isActive,
            onChanged: (String? code) {
              if (code != null) {
                controller.setSelfLanguage(code);
              }
            },
          ),
        ),
        const Padding(
          padding: EdgeInsets.symmetric(horizontal: 8),
          child: Icon(Icons.swap_horiz),
        ),
        Expanded(
          child: _LanguagePicker(
            label: 'They speak',
            value: state.partnerLanguage,
            allowAutomatic: true,
            excluded: state.selfLanguage,
            onChanged: controller.setPartnerLanguage,
          ),
        ),
      ],
    );
  }
}

class _LanguagePicker extends StatelessWidget {
  const _LanguagePicker({
    required this.label,
    required this.value,
    required this.onChanged,
    this.enabled = true,
    this.allowAutomatic = false,
    this.excluded,
  });

  final String label;
  final String? value;
  final bool enabled;

  /// Offers "Detect automatically" as a choice (the partner's side only).
  final bool allowAutomatic;

  /// A language the other side already uses, which would make no sense here.
  final String? excluded;

  final ValueChanged<String?> onChanged;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Text(label, style: Theme.of(context).textTheme.labelMedium),
        DropdownButton<String?>(
          isExpanded: true,
          value: value,
          onChanged: enabled ? onChanged : null,
          items: <DropdownMenuItem<String?>>[
            if (allowAutomatic)
              const DropdownMenuItem<String?>(
                child: Text('Detect automatically'),
              ),
            for (final InterpreterLanguage language in interpreterLanguages)
              if (language.code != excluded)
                DropdownMenuItem<String?>(
                  value: language.code,
                  child: Text(language.name),
                ),
          ],
        ),
      ],
    );
  }
}

class _StatusLine extends StatelessWidget {
  const _StatusLine({required this.phase});

  final VoicePhase phase;

  @override
  Widget build(BuildContext context) {
    // The Orb's own semantics, so this screen and the Orb never describe the
    // same state in two different ways.
    return Semantics(
      liveRegion: true,
      label: OrbSemantics.label(_orb(phase)),
      child: Row(
        children: <Widget>[
          Icon(_icon(phase)),
          const SizedBox(width: 12),
          Text(
            _label(phase),
            style: Theme.of(context).textTheme.titleMedium,
          ),
        ],
      ),
    );
  }

  OrbState _orb(VoicePhase phase) => switch (phase) {
        VoicePhase.idle => OrbState.idle,
        VoicePhase.connecting => OrbState.thinking,
        VoicePhase.listening => OrbState.listening,
        VoicePhase.processing => OrbState.thinking,
        VoicePhase.speaking => OrbState.speaking,
        VoicePhase.interrupted => OrbState.listening,
        VoicePhase.permissionDenied => OrbState.permission,
        VoicePhase.error => OrbState.error,
      };

  IconData _icon(VoicePhase phase) => switch (phase) {
        VoicePhase.idle => Icons.translate,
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
        VoicePhase.processing => 'Translating',
        VoicePhase.speaking => 'Speaking',
        VoicePhase.interrupted => 'Stopped',
        VoicePhase.permissionDenied => 'Microphone not allowed',
        VoicePhase.error => 'Something went wrong',
      };
}

class _Conversation extends StatelessWidget {
  const _Conversation({required this.state});

  final InterpreterState state;

  @override
  Widget build(BuildContext context) {
    final String heard =
        state.heard.isNotEmpty ? state.heard : state.partialTranscript;
    final bool hasLive = heard.isNotEmpty || state.liveTranslation.isNotEmpty;

    if (state.lines.isEmpty && !hasLive) {
      return Center(
        child: Text(
          state.isActive
              ? 'Say something, or hand the phone over.'
              : 'Pick the languages, then start. Each of you can just talk.',
          textAlign: TextAlign.center,
          style: Theme.of(context).textTheme.bodyLarge,
        ),
      );
    }

    return ListView(
      children: <Widget>[
        for (final InterpretedLine line in state.lines)
          _Bubble(
            original: line.original,
            translation: line.translation,
            languageName: interpreterLanguageName(line.sourceLanguage),
            alignEnd: line.isOwner,
          ),
        if (hasLive)
          _Bubble(
            original: heard,
            translation: state.liveTranslation,
            languageName: '',
            alignEnd: false,
            provisional: true,
          ),
      ],
    );
  }
}

class _Bubble extends StatelessWidget {
  const _Bubble({
    required this.original,
    required this.translation,
    required this.languageName,
    required this.alignEnd,
    this.provisional = false,
  });

  final String original;
  final String translation;
  final String languageName;

  /// The phone owner's sentences sit on the right, the other person's left.
  final bool alignEnd;

  /// Still being heard or translated: rendered as a guess, for the same reason
  /// the voice screen italicises a partial transcript.
  final bool provisional;

  @override
  Widget build(BuildContext context) {
    final ThemeData theme = Theme.of(context);
    final ColorScheme colors = theme.colorScheme;
    final Color background =
        alignEnd ? colors.primaryContainer : colors.secondaryContainer;
    final Color foreground =
        alignEnd ? colors.onPrimaryContainer : colors.onSecondaryContainer;
    final FontStyle style = provisional ? FontStyle.italic : FontStyle.normal;

    return Align(
      alignment: alignEnd ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4),
        padding: const EdgeInsets.all(12),
        constraints: BoxConstraints(
          maxWidth: MediaQuery.sizeOf(context).width * 0.85,
        ),
        decoration: BoxDecoration(
          color: background,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            if (original.isNotEmpty)
              Text(
                languageName.isEmpty ? original : '$languageName: $original',
                style: theme.textTheme.bodySmall?.copyWith(
                  color: foreground,
                  fontStyle: style,
                ),
              ),
            if (translation.isNotEmpty)
              Text(
                translation,
                style: theme.textTheme.bodyLarge?.copyWith(
                  color: foreground,
                  fontStyle: style,
                  fontWeight: FontWeight.w600,
                ),
              ),
          ],
        ),
      ),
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

  final InterpreterState state;
  final InterpreterController controller;

  @override
  Widget build(BuildContext context) {
    if (!state.isActive) {
      return FilledButton.icon(
        onPressed: () => unawaited(controller.start()),
        icon: const Icon(Icons.translate),
        label: const Text('Start interpreting'),
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        OutlinedButton.icon(
          // Only worth offering once there is something the server has not
          // been asked to keep.
          onPressed: state.unsavedCount > 0 && !state.saving
              ? () => unawaited(controller.save())
              : null,
          icon: const Icon(Icons.save_outlined),
          label: Text(state.saving ? 'Saving...' : 'Save conversation'),
        ),
        const SizedBox(height: 8),
        FilledButton(
          onPressed: () => unawaited(_askAndStop(context, state, controller)),
          child: const Text('Stop'),
        ),
      ],
    );
  }
}

enum _LeaveChoice { save, discard, keepGoing }

/// End the session, asking first when there is an unsaved conversation.
///
/// Returns whether the session ended. A save that fails leaves it running with
/// the reason on screen, so nothing is lost by trying.
Future<bool> _askAndStop(
  BuildContext context,
  InterpreterState state,
  InterpreterController controller,
) async {
  if (state.unsavedCount == 0) {
    await controller.stop();
    return true;
  }

  final _LeaveChoice? choice = await showDialog<_LeaveChoice>(
    context: context,
    builder: (BuildContext context) => const _SaveBeforeLeavingDialog(),
  );
  switch (choice) {
    case _LeaveChoice.save:
      if (!await controller.save()) {
        return false;
      }
      await controller.stop();
      return true;
    case _LeaveChoice.discard:
      await controller.stop();
      return true;
    case _LeaveChoice.keepGoing:
    case null:
      return false;
  }
}

/// The back button: same question, then actually leave.
Future<void> _confirmLeave(
  BuildContext context,
  InterpreterState state,
  InterpreterController controller,
) async {
  final bool ended = await _askAndStop(context, state, controller);
  if (ended && context.mounted) {
    Navigator.of(context).pop();
  }
}

class _SaveBeforeLeavingDialog extends StatelessWidget {
  const _SaveBeforeLeavingDialog();

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Save this conversation?'),
      content: const Text(
        'Nothing said here is kept unless you save it.',
      ),
      actions: <Widget>[
        TextButton(
          onPressed: () => Navigator.of(context).pop(_LeaveChoice.keepGoing),
          child: const Text('Keep interpreting'),
        ),
        TextButton(
          onPressed: () => Navigator.of(context).pop(_LeaveChoice.discard),
          child: const Text("Don't save"),
        ),
        FilledButton(
          onPressed: () => Navigator.of(context).pop(_LeaveChoice.save),
          child: const Text('Save'),
        ),
      ],
    );
  }
}
