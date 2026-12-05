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
import '../orb/orb_view.dart';
import 'conversation_controller.dart';
import 'conversation_state.dart';

/// The core conversation loop.
///
/// Acceptance for TASK 20: usable **without technical controls**. There is no
/// model picker, no token counter, no retry-with-backoff toggle, no request id
/// on screen. What a person needs is the Orb, the conversation, and one field
/// to type in.
///
/// Loading and error are distinct states with distinct surfaces: a spinner that
/// silently becomes a failure teaches people to distrust the spinner.
class ConversationScreen extends ConsumerStatefulWidget {
  const ConversationScreen({super.key});

  @override
  ConsumerState<ConversationScreen> createState() => _ConversationScreenState();
}

class _ConversationScreenState extends ConsumerState<ConversationScreen> {
  final TextEditingController _input = TextEditingController();
  final ScrollController _scroll = ScrollController();

  @override
  void dispose() {
    _input.dispose();
    _scroll.dispose();
    super.dispose();
  }

  void _send() {
    final String text = _input.text;
    if (text.trim().isEmpty) {
      return;
    }
    _input.clear();
    ref.read(conversationControllerProvider.notifier).send(text);
  }

  @override
  Widget build(BuildContext context) {
    final ConversationState state = ref.watch(conversationControllerProvider);

    // "Start the interpreter" (M13.3): open it on top of this screen, with the
    // languages the person named. Back returns here.
    ref.listen<InterpreterLaunch?>(
      conversationControllerProvider
          .select((ConversationState s) => s.interpreterLaunch),
      (InterpreterLaunch? previous, InterpreterLaunch? launch) {
        if (launch == null) {
          return;
        }
        ref
            .read(conversationControllerProvider.notifier)
            .clearInterpreterLaunch();
        unawaited(
          Navigator.of(context).pushNamed(
            AppRoutes.interpreter,
            arguments: launch,
          ),
        );
      },
    );

    return Scaffold(
      // The only way into the Permission Center and the memory list: both
      // screens exist as routes, and nothing else on screen leads to them.
      appBar: AppBar(
        backgroundColor: Colors.transparent,
        elevation: 0,
        scrolledUnderElevation: 0,
        actions: <Widget>[
          PopupMenuButton<String>(
            tooltip: 'Menu',
            onSelected: (String route) =>
                Navigator.of(context).pushNamed(route),
            itemBuilder: (BuildContext context) =>
                const <PopupMenuEntry<String>>[
              PopupMenuItem<String>(
                value: AppRoutes.permissions,
                child: Text('Permissions'),
              ),
              PopupMenuItem<String>(
                value: AppRoutes.memories,
                child: Text('Memories'),
              ),
              PopupMenuItem<String>(
                value: AppRoutes.settings,
                child: Text('Settings'),
              ),
            ],
          ),
        ],
      ),
      body: SafeArea(
        child: Column(
          children: <Widget>[
            _OrbHeader(state: state),
            if (ref.watch(carModeProvider)) const CarPanel(),
            Expanded(
              child: state.turns.isEmpty
                  ? const _EmptyState()
                  : _TurnList(turns: state.turns, controller: _scroll),
            ),
            if (state.permissionMessage != null)
              _Banner(
                message: state.permissionMessage!,
                // Warm, not alarming: this is a request, not a fault.
                tone: _BannerTone.request,
                actionKey: const Key('banner-permissions'),
                actionLabel: 'Open Permissions',
                onAction: () =>
                    Navigator.of(context).pushNamed(AppRoutes.permissions),
              ),
            if (state.pendingAction != null)
              DeviceActionCard(
                pending: state.pendingAction!,
                onConfirm: (ContactMatch? choice) => ref
                    .read(conversationControllerProvider.notifier)
                    .confirmPendingAction(choice: choice),
                onCancel: () => ref
                    .read(conversationControllerProvider.notifier)
                    .cancelPendingAction(),
                onPlace: (ReminderDestination destination) => ref
                    .read(conversationControllerProvider.notifier)
                    .placePendingReminder(destination),
                onReadCalendar: ({required bool always}) => ref
                    .read(conversationControllerProvider.notifier)
                    .allowPendingCalendar(always: always),
              ),
            if (state.errorMessage != null)
              _Banner(
                message: state.errorMessage!,
                tone: _BannerTone.problem,
                // Same turn, same id: the server deduplicates or replays, so a
                // retry can never produce a second answer or a second save.
                onRetry: state.phase == ConversationPhase.failed
                    ? () => ref
                        .read(conversationControllerProvider.notifier)
                        .retryLastTurn()
                    : null,
                onDismiss: () =>
                    ref.read(conversationControllerProvider.notifier).clearError(),
              ),
            _Composer(
              controller: _input,
              enabled: state.canSend,
              onSend: _send,
            ),
          ],
        ),
      ),
    );
  }
}

class _OrbHeader extends StatelessWidget {
  const _OrbHeader({required this.state});

  final ConversationState state;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 24),
      child: Column(
        children: <Widget>[
          // MVP entry point only: a tap opens the voice screen, where the
          // session is actually started. The activation mechanism is isolated
          // to this one callback so it can later be replaced by background /
          // wake-word activation without touching the voice controller, the
          // providers, the socket protocol or the Brain.
          OrbView(
            state: state.orbState,
            onTap: () => Navigator.of(context).pushNamed(AppRoutes.voice),
          ),
          const SizedBox(height: 12),
          // The state in words as well as animation. A user who cannot see the
          // Orb move, or has reduced motion on, still knows what Pulse is
          // doing -- and so does anyone glancing at the screen.
          Text(
            OrbSemantics.label(state.orbState),
            style: Theme.of(context).textTheme.bodyMedium,
            // Excluded from semantics: the Orb already announces this, and
            // announcing it twice is noise for a screen-reader user.
            semanticsLabel: '',
          ),
        ],
      ),
    );
  }
}

class _EmptyState extends StatelessWidget {
  const _EmptyState();

  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 32),
        child: Text(
          'Say anything, or type below.',
          textAlign: TextAlign.center,
          style: Theme.of(context).textTheme.bodyLarge,
        ),
      ),
    );
  }
}

class _TurnList extends StatelessWidget {
  const _TurnList({required this.turns, required this.controller});

  final List<ConversationTurn> turns;
  final ScrollController controller;

  @override
  Widget build(BuildContext context) {
    return ListView.builder(
      controller: controller,
      padding: const EdgeInsets.symmetric(horizontal: 16),
      itemCount: turns.length,
      itemBuilder: (BuildContext context, int index) {
        final ConversationTurn turn = turns[index];
        final bool mine = turn.role == TurnRole.user;

        return Semantics(
          label: mine ? 'You said' : 'Pulse said',
          child: Align(
            alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
            child: Container(
              margin: const EdgeInsets.symmetric(vertical: 6),
              padding: const EdgeInsets.all(12),
              constraints: BoxConstraints(
                maxWidth: MediaQuery.of(context).size.width * 0.8,
              ),
              decoration: BoxDecoration(
                color: mine
                    ? Theme.of(context).colorScheme.primaryContainer
                    : Theme.of(context).colorScheme.surfaceContainerHighest,
                borderRadius: BorderRadius.circular(14),
              ),
              child: Text(
                turn.text,
                // A still-arriving reply is visibly unfinished, so a partial
                // answer is never mistaken for a complete one.
                style: turn.pending
                    ? Theme.of(context)
                        .textTheme
                        .bodyMedium
                        ?.copyWith(fontStyle: FontStyle.italic)
                    : Theme.of(context).textTheme.bodyMedium,
              ),
            ),
          ),
        );
      },
    );
  }
}

enum _BannerTone { request, problem }

class _Banner extends StatelessWidget {
  const _Banner({
    required this.message,
    required this.tone,
    this.onRetry,
    this.onDismiss,
    this.actionKey,
    this.actionLabel,
    this.onAction,
  });

  final String message;
  final _BannerTone tone;
  final VoidCallback? onRetry;
  final VoidCallback? onDismiss;

  /// An optional second way out, e.g. opening the Permission Center.
  final Key? actionKey;
  final String? actionLabel;
  final VoidCallback? onAction;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      // Announced when it appears: a user not looking at the screen must still
      // learn that Pulse is asking for something or that something failed.
      liveRegion: true,
      container: true,
      child: Container(
        width: double.infinity,
        margin: const EdgeInsets.fromLTRB(16, 8, 16, 0),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: tone == _BannerTone.request
              ? const Color(0x33E0A458)
              : Theme.of(context).colorScheme.surfaceContainerHighest,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Row(
          children: <Widget>[
            Expanded(
              child: Text(
                message,
                style: Theme.of(context).textTheme.bodyMedium,
              ),
            ),
            if (onAction != null && actionLabel != null)
              TextButton(
                key: actionKey,
                onPressed: onAction,
                child: Text(actionLabel!),
              ),
            if (onRetry != null)
              TextButton(
                key: const Key('banner-retry'),
                onPressed: onRetry,
                child: const Text('Try again'),
              ),
            if (onDismiss != null)
              TextButton(
                onPressed: onDismiss,
                child: const Text('Dismiss'),
              ),
          ],
        ),
      ),
    );
  }
}

class _Composer extends StatelessWidget {
  const _Composer({
    required this.controller,
    required this.enabled,
    required this.onSend,
  });

  final TextEditingController controller;
  final bool enabled;
  final VoidCallback onSend;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.all(16),
      child: Row(
        children: <Widget>[
          // Documents (M14.3): ask about a PDF, a Word file or a picture.
          IconButton(
            tooltip: 'Documents',
            onPressed: () =>
                Navigator.of(context).pushNamed(AppRoutes.documents),
            icon: const Icon(Icons.attach_file),
          ),
          Expanded(
            child: TextField(
              controller: controller,
              enabled: enabled,
              onSubmitted: (_) => onSend(),
              textInputAction: TextInputAction.send,
              minLines: 1,
              maxLines: 4,
              decoration: InputDecoration(
                hintText: enabled ? 'Type a message' : 'Pulse is busy…',
                border: const OutlineInputBorder(),
              ),
            ),
          ),
          const SizedBox(width: 8),
          Semantics(
            button: true,
            label: 'Send message',
            child: IconButton(
              // 48dp: the minimum comfortable touch target.
              iconSize: 28,
              padding: const EdgeInsets.all(10),
              onPressed: enabled ? onSend : null,
              icon: const Icon(Icons.arrow_upward),
            ),
          ),
        ],
      ),
    );
  }
}
