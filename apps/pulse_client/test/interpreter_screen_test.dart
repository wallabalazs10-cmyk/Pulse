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
}
