import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:uuid/uuid.dart';

import '../../core/errors/app_exception.dart';
import '../../core/network/providers.dart';
import '../../core/network/pulse_api_client.dart';
import 'conversation_state.dart';

/// Drives one conversation.
///
/// **The client has one way to reach anything: the Pulse API.** There is no
/// tool registry here, no model call, no provider credential. A UI action turns
/// into an HTTP request and nothing else, so the Tool Gateway's registry,
/// validation, permission and confirmation gates cannot be routed around from
/// the client — there is no second path to route around them *to*.
class ConversationController extends StateNotifier<ConversationState> {
  ConversationController(this._client) : super(const ConversationState());

  final PulseApiClient _client;

  /// Random (v4) identities for new user turns. Never derived from the text:
  /// two messages that read the same are still two turns.
  static const Uuid _uuid = Uuid();

  /// Send a message and stream the reply.
  ///
  /// A **new** user turn: it gets exactly one identity here, once, and keeps
  /// it through whatever happens to the request. Re-running the same turn
  /// goes through [retryLastTurn], never through a second `send`.
  Future<void> send(String text) async {
    final String message = text.trim();
    if (message.isEmpty || !state.canSend) {
      return;
    }

    final ConversationTurn userTurn = ConversationTurn(
      role: TurnRole.user,
      text: message,
      turnId: _uuid.v4(),
    );
    state = state.copyWith(
      turns: <ConversationTurn>[...state.turns, userTurn],
      phase: ConversationPhase.sending,
      clearError: true,
      clearPermission: true,
    );

    await _stream(userTurn);
  }

  /// Re-send the last user turn after a failure, under its original identity.
  ///
  /// The smallest explicit retry there is: no scheduler, no backoff, no new
  /// user turn. The turn already on screen is sent again with the `turn_id`
  /// it was given the first time, so the server can recognise it — and never
  /// answer or save it twice. Does nothing unless the last message failed.
  Future<void> retryLastTurn() async {
    if (state.phase != ConversationPhase.failed) {
      return;
    }
    final ConversationTurn? userTurn = _lastUserTurnAwaitingReply();
    if (userTurn == null || userTurn.turnId == null) {
      return;
    }

    state = state.copyWith(
      turns: _withoutPendingReply(),
      phase: ConversationPhase.sending,
      clearError: true,
      clearPermission: true,
    );

    await _stream(userTurn);
  }

  /// Stream the reply to [userTurn], which is already in [state].
  ///
  /// Shared by a first send and a retry, so the identity the server sees is
  /// always the turn's own and the two paths cannot drift.
  Future<void> _stream(ConversationTurn userTurn) async {
    final String message = userTurn.text;
    // Every user turn the controller creates carries an id; a turn without
    // one cannot be sent, because the server could not recognise a retry.
    final String turnId = userTurn.turnId!;

    try {
      final String conversationId =
          state.conversationId ?? await _client.createConversation();
      state = state.copyWith(conversationId: conversationId);

      final StringBuffer reply = StringBuffer();
      bool completed = false;

      await for (final ConversationEvent event in _client.streamTurn(
        conversationId: conversationId,
        text: message,
        turnId: turnId,
      )) {
        switch (event.type) {
          case ConversationEventType.textDelta:
            reply.write(event.text);
            state = state.copyWith(
              phase: ConversationPhase.streaming,
              turns: _withPendingReply(reply.toString()),
            );
          case ConversationEventType.permissionRequired:
            // Not an error: Pulse is asking, and the Orb says so.
            state = state.copyWith(
              phase: ConversationPhase.awaitingPermission,
              permissionMessage: event.text,
              turns: _withoutPendingReply(),
            );
            return;
          case ConversationEventType.error:
            throw AppException(event.text);
          case ConversationEventType.completed:
            completed = true;
        }
      }

      if (!completed) {
        // The stream ended without a completion event. The reply is partial,
        // and presenting it as finished would be the client telling the same
        // untruth the server refuses to tell.
        throw const AppException('My answer was cut short.');
      }

      state = state.copyWith(
        phase: ConversationPhase.ready,
        turns: _settledReply(reply.toString()),
      );
    } on AppException catch (error) {
      state = state.copyWith(
        phase: ConversationPhase.failed,
        errorMessage: error.message,
        turns: _withoutPendingReply(),
      );
    } catch (_) {
      // Never surface a raw exception: it can carry a URL, a header or an
      // internal path, none of which help the person reading it.
      state = state.copyWith(
        phase: ConversationPhase.failed,
        errorMessage: 'Something went wrong. Try again?',
        turns: _withoutPendingReply(),
      );
    }
  }

  /// Dismiss an error and return to a usable state.
  void clearError() {
    if (state.phase == ConversationPhase.failed) {
      state = state.copyWith(phase: ConversationPhase.ready, clearError: true);
    }
  }

  List<ConversationTurn> _withPendingReply(String text) {
    final List<ConversationTurn> turns = _withoutPendingReply();
    return <ConversationTurn>[
      ...turns,
      ConversationTurn(role: TurnRole.assistant, text: text, pending: true),
    ];
  }

  /// The last user turn, when nothing settled has been said in reply to it.
  ConversationTurn? _lastUserTurnAwaitingReply() {
    final List<ConversationTurn> settled = _withoutPendingReply();
    if (settled.isEmpty || settled.last.role != TurnRole.user) {
      return null;
    }
    return settled.last;
  }

  List<ConversationTurn> _settledReply(String text) {
    final List<ConversationTurn> turns = _withoutPendingReply();
    if (text.trim().isEmpty) {
      return turns;
    }
    return <ConversationTurn>[
      ...turns,
      ConversationTurn(role: TurnRole.assistant, text: text),
    ];
  }

  /// Drop an in-flight reply.
  ///
  /// A partial answer is discarded rather than left on screen looking whole —
  /// the same rule the server applies when it refuses to persist one.
  List<ConversationTurn> _withoutPendingReply() =>
      state.turns.where((ConversationTurn turn) => !turn.pending).toList();
}

final StateNotifierProvider<ConversationController, ConversationState>
    conversationControllerProvider =
    StateNotifierProvider<ConversationController, ConversationState>(
  (Ref ref) => ConversationController(ref.watch(pulseApiClientProvider)),
);
