import 'package:flutter_riverpod/flutter_riverpod.dart';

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

  /// Send a message and stream the reply.
  Future<void> send(String text) async {
    final String message = text.trim();
    if (message.isEmpty || !state.canSend) {
      return;
    }

    state = state.copyWith(
      turns: <ConversationTurn>[
        ...state.turns,
        ConversationTurn(role: TurnRole.user, text: message),
      ],
      phase: ConversationPhase.sending,
      clearError: true,
      clearPermission: true,
    );

    try {
      final String conversationId =
          state.conversationId ?? await _client.createConversation();
      state = state.copyWith(conversationId: conversationId);

      final StringBuffer reply = StringBuffer();
      bool completed = false;

      await for (final ConversationEvent event
          in _client.streamTurn(conversationId: conversationId, text: message)) {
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
