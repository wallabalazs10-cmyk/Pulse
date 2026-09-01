import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/features/conversation/conversation_state.dart';
import 'package:pulse_client/features/orb/orb_state.dart';

void main() {
  group('Orb states', () {
    test('all six canonical states exist', () {
      // UX Bible v0.4 §17 and Design System v0.1 §3.
      expect(OrbState.values, hasLength(6));
      expect(
        OrbState.values,
        containsAll(<OrbState>[
          OrbState.idle,
          OrbState.listening,
          OrbState.thinking,
          OrbState.speaking,
          OrbState.permission,
          OrbState.error,
        ]),
      );
    });

    test('every state has a distinct screen-reader label', () {
      final Set<String> labels =
          OrbState.values.map(OrbSemantics.label).toSet();

      // Distinct, because the label is the only signal a screen-reader user
      // gets -- two states sharing one is two states they cannot tell apart.
      expect(labels, hasLength(OrbState.values.length));
      expect(labels.every((String label) => label.trim().isNotEmpty), isTrue);
    });

    test('every state has a tap hint', () {
      for (final OrbState state in OrbState.values) {
        expect(OrbSemantics.hint(state).trim(), isNotEmpty);
      }
    });

    test('states awaiting a decision do not animate', () {
      // Motion reads as "working", which is the opposite of "waiting for you".
      expect(OrbState.permission.isContinuous, isFalse);
      expect(OrbState.error.isContinuous, isFalse);
      expect(OrbState.idle.isContinuous, isTrue);
    });

    test('only thinking and speaking count as busy', () {
      expect(OrbState.thinking.isBusy, isTrue);
      expect(OrbState.speaking.isBusy, isTrue);
      expect(OrbState.idle.isBusy, isFalse);
      expect(OrbState.error.isBusy, isFalse);
      expect(OrbState.permission.isBusy, isFalse);
    });
  });

  group('Orb state is derived from the conversation phase', () {
    test('every phase maps to a state', () {
      for (final ConversationPhase phase in ConversationPhase.values) {
        final ConversationState state = ConversationState(phase: phase);
        expect(OrbState.values, contains(state.orbState));
      }
    });

    test('a failure never looks like idle', () {
      const ConversationState failed =
          ConversationState(phase: ConversationPhase.failed);

      expect(failed.orbState, OrbState.error);
      expect(failed.orbState, isNot(OrbState.idle));
    });

    test('a permission request is not an error', () {
      const ConversationState asking =
          ConversationState(phase: ConversationPhase.awaitingPermission);

      expect(asking.orbState, OrbState.permission);
      expect(asking.orbState, isNot(OrbState.error));
    });

    test('sending shows thinking and streaming shows speaking', () {
      expect(
        const ConversationState(phase: ConversationPhase.sending).orbState,
        OrbState.thinking,
      );
      expect(
        const ConversationState(phase: ConversationPhase.streaming).orbState,
        OrbState.speaking,
      );
    });

    test('a user may retry after a failure', () {
      // Blocked while busy, but a failed turn must not strand the user.
      expect(
        const ConversationState(phase: ConversationPhase.failed).canSend,
        isTrue,
      );
      expect(
        const ConversationState(phase: ConversationPhase.sending).canSend,
        isFalse,
      );
      expect(
        const ConversationState(phase: ConversationPhase.streaming).canSend,
        isFalse,
      );
    });
  });
}
