import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/features/interpreter/interpreter_controller.dart';
import 'package:pulse_client/features/interpreter/interpreter_screen.dart';

import 'interpreter_test_support.dart';

/// The interpreter screen against a controller built on fakes. Layout on a
/// real device is not covered here.

Widget _app(InterpreterHarness harness) => ProviderScope(
      overrides: <Override>[
        interpreterControllerProvider.overrideWith(
          (ref) => harness.controller,
        ),
      ],
      child: const MaterialApp(home: InterpreterScreen()),
    );

/// A few explicit frames: the fakes complete on microtasks, and nothing here
/// animates forever, but an explicit count keeps the test independent of that.
Future<void> _frames(WidgetTester tester) async {
  for (int i = 0; i < 4; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
}

/// Closing a session cancels stream subscriptions, whose futures complete on
/// the real event loop -- which a widget test's fake clock never visits. A few
/// short real-time turns, each followed by a pump, let that teardown finish.
Future<void> _teardown(WidgetTester tester) async {
  for (int i = 0; i < 3; i++) {
    await tester.runAsync<void>(
      () => Future<void>.delayed(const Duration(milliseconds: 20)),
    );
    await tester.pump(const Duration(milliseconds: 50));
  }
}

void main() {
  testWidgets('before a session it offers the languages and a start button',
      (WidgetTester tester) async {
    final InterpreterHarness harness = InterpreterHarness();

    await tester.pumpWidget(_app(harness));

    expect(find.text('Start interpreting'), findsOneWidget);
    expect(find.text('Magyar'), findsOneWidget);
    expect(find.text('Detect automatically'), findsOneWidget);
    expect(find.text('Read translations aloud'), findsOneWidget);
    expect(find.text('Ready'), findsOneWidget);
  });

  testWidgets('a translation appears with what was said', (
    WidgetTester tester,
  ) async {
    final InterpreterHarness harness =
        InterpreterHarness(partnerLanguage: 'de');
    await tester.pumpWidget(_app(harness));

    await tester.tap(find.text('Start interpreting'));
    await _frames(tester);
    expect(find.text('Listening'), findsOneWidget);
    expect(find.text('Stop'), findsOneWidget);

    harness.socket.receive(interpretationFrame());
    await _frames(tester);

    expect(find.text('Wo ist der Bahnhof?'), findsOneWidget);
    expect(find.text('Magyar: Hol van az állomás?'), findsOneWidget);
  });

  testWidgets('the read-aloud switch tells the server', (
    WidgetTester tester,
  ) async {
    final InterpreterHarness harness =
        InterpreterHarness(partnerLanguage: 'de');
    await tester.pumpWidget(_app(harness));
    await tester.tap(find.text('Start interpreting'));
    await _frames(tester);

    await tester.tap(find.byType(Switch));
    await _frames(tester);

    expect(harness.state.readAloud, isFalse);
    expect(harness.socket.controls.last, <String, Object?>{
      'type': 'config',
      'speak': false,
    });
  });

  testWidgets('a failed sentence shows its message and can be dismissed', (
    WidgetTester tester,
  ) async {
    final InterpreterHarness harness =
        InterpreterHarness(partnerLanguage: 'de');
    await tester.pumpWidget(_app(harness));
    await tester.tap(find.text('Start interpreting'));
    await _frames(tester);

    harness.socket.receive(
      eventFrame('error', <String, Object?>{
        'code': 'PROVIDER_UNAVAILABLE',
        'message': 'The model is unavailable.',
      }),
    );
    await _frames(tester);
    expect(find.text('The model is unavailable.'), findsOneWidget);
    expect(find.text('Stop'), findsOneWidget);

    await tester.tap(find.text('Dismiss'));
    await _frames(tester);

    expect(find.text('The model is unavailable.'), findsNothing);
  });

  testWidgets('saving is offered once something was translated', (
    WidgetTester tester,
  ) async {
    final InterpreterHarness harness =
        InterpreterHarness(partnerLanguage: 'de');
    await tester.pumpWidget(_app(harness));
    await tester.tap(find.text('Start interpreting'));
    await _frames(tester);

    // Nothing to keep yet: the button does nothing.
    await tester.tap(find.text('Save conversation'));
    await _frames(tester);
    expect(
      harness.socket.controls.where((c) => c['type'] == 'save'),
      isEmpty,
    );

    harness.socket.receive(interpretationFrame());
    await _frames(tester);
    await tester.tap(find.text('Save conversation'));
    await _frames(tester);
    expect(
      harness.socket.controls.where((c) => c['type'] == 'save'),
      hasLength(1),
    );

    harness.socket.receive(
      eventFrame('interpretation_saved', <String, Object?>{
        'conversation_id': 'conversation-1',
        'saved': 1,
        'omitted': 0,
      }),
    );
    await _frames(tester);

    expect(find.text('Saved to your conversations.'), findsOneWidget);
  });

  testWidgets('stopping with an unsaved conversation asks first', (
    WidgetTester tester,
  ) async {
    final InterpreterHarness harness =
        InterpreterHarness(partnerLanguage: 'de');
    await tester.pumpWidget(_app(harness));
    await tester.tap(find.text('Start interpreting'));
    await _frames(tester);
    harness.socket.receive(interpretationFrame());
    await _frames(tester);

    await tester.tap(find.text('Stop'));
    await _frames(tester);
    expect(find.text('Save this conversation?'), findsOneWidget);

    await tester.tap(find.text('Keep interpreting'));
    await _frames(tester);
    expect(harness.socket.closeCalls, 0);
    expect(harness.state.isActive, isTrue);

    await tester.tap(find.text('Stop'));
    await _frames(tester);
    await tester.tap(find.text("Don't save"));
    await _frames(tester);
    await _teardown(tester);
    expect(harness.socket.closeCalls, 1);
    expect(harness.state.isActive, isFalse);
  });

  testWidgets('stopping with nothing to save does not ask', (
    WidgetTester tester,
  ) async {
    final InterpreterHarness harness =
        InterpreterHarness(partnerLanguage: 'de');
    await tester.pumpWidget(_app(harness));
    await tester.tap(find.text('Start interpreting'));
    await _frames(tester);

    await tester.tap(find.text('Stop'));
    await _frames(tester);
    await _teardown(tester);

    expect(find.text('Save this conversation?'), findsNothing);
    expect(harness.socket.closeCalls, 1);
  });

  testWidgets('the dialog can save before stopping', (
    WidgetTester tester,
  ) async {
    final InterpreterHarness harness =
        InterpreterHarness(partnerLanguage: 'de');
    await tester.pumpWidget(_app(harness));
    await tester.tap(find.text('Start interpreting'));
    await _frames(tester);
    harness.socket.receive(interpretationFrame());
    await _frames(tester);

    await tester.tap(find.text('Stop'));
    await _frames(tester);
    await tester.tap(find.text('Save'));
    await _frames(tester);
    expect(
      harness.socket.controls.where((c) => c['type'] == 'save'),
      hasLength(1),
    );
    expect(harness.socket.closeCalls, 0);

    harness.socket.receive(
      eventFrame('interpretation_saved', <String, Object?>{
        'conversation_id': 'conversation-1',
        'saved': 1,
        'omitted': 0,
      }),
    );
    await _frames(tester);
    await _teardown(tester);

    expect(harness.socket.closeCalls, 1);
    expect(harness.state.isActive, isFalse);
  });
}
