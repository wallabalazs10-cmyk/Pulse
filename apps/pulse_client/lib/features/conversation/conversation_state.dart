import 'package:flutter/foundation.dart';

import '../../platform/android/device_action_flow.dart';
import '../interpreter/interpreter_launch.dart';
import '../orb/orb_state.dart';

/// Who said a line.
enum TurnRole { user, assistant }

/// One line of conversation as the client holds it.
@immutable
class ConversationTurn {
  const ConversationTurn({
    required this.role,
    required this.text,
    this.turnId,
    this.pending = false,
  });

  final TurnRole role;
  final String text;

  /// The turn's identity, generated on this device when the user sends it
  /// (M8.2). It is sent to the server as `turn_id`, the idempotency key that
  /// keys everything the turn does there — so a retry of the *same* turn must
  /// carry the *same* id, and two different turns must never share one.
  ///
  /// Only user turns have one: every user turn the controller creates does,
  /// and it is never regenerated for that turn. Replies are identified by the
  /// server, from the user turn's id, so an assistant turn carries none.
  /// It is identity, not content — the text is never part of it.
  final String? turnId;

  /// Still arriving. Rendered differently so a half-finished reply is never
  /// mistaken for a complete one.
  final bool pending;

  ConversationTurn copyWith({String? text, bool? pending}) => ConversationTurn(
        role: role,
        text: text ?? this.text,
        turnId: turnId,
        pending: pending ?? this.pending,
      );
}

/// What the conversation screen is doing.
///
/// The Orb state is **derived** from this rather than set alongside it. Two
/// fields that must agree eventually disagree, and the one the user sees is the
/// Orb — so it is computed, never assigned.
enum ConversationPhase {
  ready,
  sending,
  streaming,
  awaitingPermission,
  failed,
}

@immutable
class ConversationState {
  const ConversationState({
    this.turns = const <ConversationTurn>[],
    this.phase = ConversationPhase.ready,
    this.errorMessage,
    this.permissionMessage,
    this.conversationId,
    this.pendingAction,
    this.interpreterLaunch,
  });

  final List<ConversationTurn> turns;
  final ConversationPhase phase;

  /// A call or message waiting for the person's confirmation (M12.3).
  final PendingDeviceAction? pendingAction;

  /// The person asked to start the interpreter (M13.3). The screen opens it
  /// and clears this.
  final InterpreterLaunch? interpreterLaunch;

  /// User-safe. Never a stack trace, never a provider message.
  final String? errorMessage;

  final String? permissionMessage;
  final String? conversationId;

  /// The Orb state for this phase.
  ///
  /// The single mapping from what the app is doing to what the user sees.
  OrbState get orbState => switch (phase) {
        ConversationPhase.ready => OrbState.idle,
        ConversationPhase.sending => OrbState.thinking,
        ConversationPhase.streaming => OrbState.speaking,
        ConversationPhase.awaitingPermission => OrbState.permission,
        ConversationPhase.failed => OrbState.error,
      };

  /// Whether a new message may be sent.
  ///
  /// Blocked while busy, but **not** while failed: a user whose last message
  /// failed must be able to try again without restarting anything.
  bool get canSend =>
      phase == ConversationPhase.ready || phase == ConversationPhase.failed;

  bool get isBusy => orbState.isBusy;

  ConversationState copyWith({
    List<ConversationTurn>? turns,
    ConversationPhase? phase,
    String? errorMessage,
    String? permissionMessage,
    String? conversationId,
    PendingDeviceAction? pendingAction,
    InterpreterLaunch? interpreterLaunch,
    bool clearError = false,
    bool clearPermission = false,
    bool clearPendingAction = false,
    bool clearInterpreterLaunch = false,
  }) =>
      ConversationState(
        turns: turns ?? this.turns,
        phase: phase ?? this.phase,
        errorMessage: clearError ? null : errorMessage ?? this.errorMessage,
        permissionMessage:
            clearPermission ? null : permissionMessage ?? this.permissionMessage,
        conversationId: conversationId ?? this.conversationId,
        pendingAction:
            clearPendingAction ? null : pendingAction ?? this.pendingAction,
        interpreterLaunch: clearInterpreterLaunch
            ? null
            : interpreterLaunch ?? this.interpreterLaunch,
      );
}
