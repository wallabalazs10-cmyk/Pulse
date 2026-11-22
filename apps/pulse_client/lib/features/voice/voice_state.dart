import 'package:flutter/foundation.dart';

import '../../platform/android/device_action_flow.dart';
import '../interpreter/interpreter_launch.dart';
import '../orb/orb_state.dart';

/// What the voice session is doing.
///
/// These are the server's lifecycle states, not a second vocabulary: the
/// backend emits `session_state` with `LISTENING`, `PROCESSING`, `SPEAKING`
/// and `INTERRUPTED`, and the client mirrors them. [connecting] and
/// [permissionDenied] are the two the client owns, because they happen before
/// there is a session for the server to have an opinion about.
enum VoicePhase {
  idle,
  connecting,
  listening,
  processing,
  speaking,
  interrupted,
  permissionDenied,
  error,
}

@immutable
class VoiceState {
  const VoiceState({
    this.phase = VoicePhase.idle,
    this.partialTranscript = '',
    this.finalTranscript = '',
    this.replyText = '',
    this.errorMessage,
    this.conversationId,
    this.pendingAction,
    this.interpreterLaunch,
  });

  final VoicePhase phase;

  /// A call or message waiting for the person's confirmation (M12.3).
  final PendingDeviceAction? pendingAction;

  /// The person asked to start the interpreter (M13.3). The screen opens it
  /// and clears this; the voice session has already been closed by then.
  final InterpreterLaunch? interpreterLaunch;

  /// Live feedback while the user speaks. Revisable, and shown as such.
  final String partialTranscript;

  /// What the server settled on. This is what became a conversation turn.
  final String finalTranscript;

  /// The reply, accumulated from the Brain's `text_delta` events, so the user
  /// can read the answer whether or not the audio arrives.
  final String replyText;

  /// User-safe. Never a provider message, a URL or a stack trace.
  final String? errorMessage;

  final String? conversationId;

  /// The Orb state for this phase.
  ///
  /// Derived rather than stored, for the reason the conversation screen
  /// already gives: two fields that must agree eventually disagree, and the
  /// one the user sees is the Orb.
  OrbState get orbState => switch (phase) {
        VoicePhase.idle => OrbState.idle,
        VoicePhase.connecting => OrbState.thinking,
        VoicePhase.listening => OrbState.listening,
        VoicePhase.processing => OrbState.thinking,
        VoicePhase.speaking => OrbState.speaking,
        // Interrupted means Pulse stopped talking and the floor is the
        // user's again, which is what listening looks like.
        VoicePhase.interrupted => OrbState.listening,
        VoicePhase.permissionDenied => OrbState.permission,
        VoicePhase.error => OrbState.error,
      };

  /// Whether a session is live in any form.
  bool get isActive => switch (phase) {
        VoicePhase.connecting => true,
        VoicePhase.listening => true,
        VoicePhase.processing => true,
        VoicePhase.speaking => true,
        VoicePhase.interrupted => true,
        VoicePhase.idle => false,
        VoicePhase.permissionDenied => false,
        VoicePhase.error => false,
      };

  /// Whether the microphone should be open right now.
  ///
  /// The server's half-duplex contract, stated once: audio is only sent while
  /// the session is listening, and the server refuses it otherwise.
  bool get shouldCapture => phase == VoicePhase.listening;

  VoiceState copyWith({
    VoicePhase? phase,
    String? partialTranscript,
    String? finalTranscript,
    String? replyText,
    String? errorMessage,
    String? conversationId,
    PendingDeviceAction? pendingAction,
    InterpreterLaunch? interpreterLaunch,
    bool clearError = false,
    bool clearPendingAction = false,
    bool clearInterpreterLaunch = false,
  }) =>
      VoiceState(
        phase: phase ?? this.phase,
        partialTranscript: partialTranscript ?? this.partialTranscript,
        finalTranscript: finalTranscript ?? this.finalTranscript,
        replyText: replyText ?? this.replyText,
        errorMessage: clearError ? null : errorMessage ?? this.errorMessage,
        conversationId: conversationId ?? this.conversationId,
        pendingAction:
            clearPendingAction ? null : pendingAction ?? this.pendingAction,
        interpreterLaunch: clearInterpreterLaunch
            ? null
            : interpreterLaunch ?? this.interpreterLaunch,
      );
}
