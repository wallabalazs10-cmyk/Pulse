import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/app/router.dart';
import 'package:pulse_client/core/auth/auth_token_provider.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/providers.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/conversation/conversation_screen.dart';
import 'package:pulse_client/features/interpreter/interpreter_controller.dart';
import 'package:pulse_client/features/interpreter/interpreter_launch.dart';
import 'package:pulse_client/features/interpreter/interpreter_screen.dart';
import 'package:pulse_client/features/voice/voice_controller.dart';
import 'package:pulse_client/features/voice/voice_screen.dart';
import 'package:pulse_client/features/voice/voice_state.dart';
import 'package:pulse_client/platform/android/device_actions.dart';

import 'interpreter_test_support.dart' as support;
import 'voice_controller_test.dart' show FakeMicrophone, FakePlayer, FakeSocket;

/// M13.3: "start the interpreter" by voice or by text.
///
/// The Brain's `device_action` is decoded, handed from whichever controller
/// received it to the screen, and the interpreter opens with the languages the
/// person named and starts listening. Fakes stand in for the microphone, the
/// speaker and the socket: nothing here proves that audio was captured or
/// translated, or that the phone's screens look right.
void main() {
  group('decoding', () {
    test('both languages and neither are accepted', () {
      final DeviceActionRequest? both = DeviceActionRequest.fromPayload(
        <String, dynamic>{
          'action': 'start_interpreter',
          'self_language': 'hu',
          'partner_language': 'en',
        },
      );
      expect(both?.kind, DeviceActionKind.startInterpreter);
      expect(both?.selfLanguage, 'hu');
      expect(both?.partnerLanguage, 'en');
      expect(both?.requiresConfirmation, isFalse);

      final DeviceActionRequest? none = DeviceActionRequest.fromPayload(
        <String, dynamic>{'action': 'start_interpreter'},
      );
      expect(none?.kind, DeviceActionKind.startInterpreter);
      expect(none?.selfLanguage, isNull);
      expect(none?.partnerLanguage, isNull);
    });

    test('a value that is not a language code is dropped, not trusted', () {
      for (final Object? bad in <Object?>[
        'English',
        'h',
        '',
        '  ',
        'hu-HU',
        42,
        null,
        <String>['en'],
      ]) {
        final DeviceActionRequest? request = DeviceActionRequest.fromPayload(
          <String, dynamic>{
            'action': 'start_interpreter',
            'self_language': 'hu',
            'partner_language': bad,
          },
        );
        expect(request?.selfLanguage, 'hu', reason: '$bad');
        expect(request?.partnerLanguage, isNull, reason: '$bad');
      }
    });

    test('a code is lower-cased and trimmed', () {
      final DeviceActionRequest? request = DeviceActionRequest.fromPayload(
        <String, dynamic>{
          'action': 'start_interpreter',
          'partner_language': ' DE ',
        },
      );

      expect(request?.partnerLanguage, 'de');
    });

    test('it decodes from the text stream too', () {
      final ConversationEvent? event = ConversationEvent.decode(
        'device_action',
        '{"trace_id":"t","action":"start_interpreter","partner_language":"de"}',
      );

      expect(event?.type, ConversationEventType.deviceAction);
      expect(event?.action?.kind, DeviceActionKind.startInterpreter);
      expect(event?.action?.partnerLanguage, 'de');
    });
  });

  group('InterpreterController.useLanguagesOf', () {
    test('applies the languages the interpreter can speak', () {
      final support.InterpreterHarness harness = support.InterpreterHarness();

      harness.controller.useLanguagesOf(
        const InterpreterLaunch(selfLanguage: 'en', partnerLanguage: 'de'),
      );

      expect(harness.state.selfLanguage, 'en');
      expect(harness.state.partnerLanguage, 'de');
      harness.controller.dispose();
    });

    test('ignores a language it does not offer and keeps its defaults', () {
      final support.InterpreterHarness harness = support.InterpreterHarness();

      harness.controller.useLanguagesOf(
        const InterpreterLaunch(selfLanguage: 'xx', partnerLanguage: 'zz'),
      );

      expect(harness.state.selfLanguage, 'hu');
      expect(harness.state.partnerLanguage, isNull);
      harness.controller.dispose();
    });

    test('a partner equal to the owner is refused, not turned around', () {
      final support.InterpreterHarness harness = support.InterpreterHarness();

      harness.controller.useLanguagesOf(
        const InterpreterLaunch(selfLanguage: 'hu', partnerLanguage: 'hu'),
      );

      expect(harness.state.selfLanguage, 'hu');
      expect(harness.state.partnerLanguage, isNull);
      harness.controller.dispose();
    });

    test('the owner is applied first, so a named partner survives it', () {
      final support.InterpreterHarness harness = support.InterpreterHarness(
        selfLanguage: 'hu',
        partnerLanguage: 'en',
      );

      harness.controller.useLanguagesOf(
        const InterpreterLaunch(selfLanguage: 'en', partnerLanguage: 'hu'),
      );

      expect(harness.state.selfLanguage, 'en');
      expect(harness.state.partnerLanguage, 'hu');
      harness.controller.dispose();
    });
  });

  group('InterpreterScreen', () {
    Widget app(support.InterpreterHarness harness, InterpreterLaunch? launch) =>
        ProviderScope(
          overrides: <Override>[
            interpreterControllerProvider.overrideWith(
              (Ref ref) => harness.controller,
            ),
          ],
          child: MaterialApp(home: InterpreterScreen(launch: launch)),
        );

    Future<void> frames(WidgetTester tester) async {
      for (int i = 0; i < 4; i++) {
        await tester.pump(const Duration(milliseconds: 50));
      }
    }

    // Closing a session cancels stream subscriptions, whose futures complete
    // on the real event loop, which a widget test's fake clock never visits.
    Future<void> teardown(WidgetTester tester) async {
      for (int i = 0; i < 3; i++) {
        await tester.runAsync<void>(
          () => Future<void>.delayed(const Duration(milliseconds: 20)),
        );
        await tester.pump(const Duration(milliseconds: 50));
      }
    }

    testWidgets('opened for a launch it takes the languages and listens',
        (WidgetTester tester) async {
      final support.InterpreterHarness harness = support.InterpreterHarness();

      await tester.pumpWidget(
        app(
          harness,
          const InterpreterLaunch(selfLanguage: 'hu', partnerLanguage: 'en'),
        ),
      );
      await frames(tester);

      expect(harness.state.partnerLanguage, 'en');
      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.socket.controls.first, <String, Object?>{
        'type': 'config',
        'mode': 'interpreter',
        'self_language': 'hu',
        'partner_language': 'en',
        'speak': true,
      });
      expect(find.text('Listening'), findsOneWidget);

      await tester.tap(find.text('Stop'));
      await frames(tester);
      await teardown(tester);
    });

    testWidgets('opened without a launch it waits for the person',
        (WidgetTester tester) async {
      final support.InterpreterHarness harness = support.InterpreterHarness();

      await tester.pumpWidget(app(harness, null));
      await frames(tester);

      expect(harness.state.phase, VoicePhase.idle);
      expect(harness.socket.controls, isEmpty);
      expect(find.text('Start interpreting'), findsOneWidget);
    });

    testWidgets('a launch that must not start only prepares the languages',
        (WidgetTester tester) async {
      final support.InterpreterHarness harness = support.InterpreterHarness();

      await tester.pumpWidget(
        app(
          harness,
          const InterpreterLaunch(partnerLanguage: 'de', autoStart: false),
        ),
      );
      await frames(tester);

      expect(harness.state.partnerLanguage, 'de');
      expect(harness.state.phase, VoicePhase.idle);
      expect(harness.socket.controls, isEmpty);
    });

    testWidgets('a refused microphone is shown, not a silent start',
        (WidgetTester tester) async {
      final support.InterpreterHarness harness =
          support.InterpreterHarness(granted: false);

      await tester.pumpWidget(app(harness, const InterpreterLaunch()));
      await frames(tester);

      expect(harness.state.phase, VoicePhase.permissionDenied);
      expect(harness.socket.controls, isEmpty);
    });
  });

  group('VoiceController', () {
    test('hands over to the interpreter after closing its own session',
        () async {
      final FakeMicrophone microphone = FakeMicrophone();
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = VoiceController(
        microphone: microphone,
        player: FakePlayer(),
        socket: socket,
        tokens: StaticAuthTokenProvider('test-access-token'),
        url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
      );
      await controller.start();
      await support.settle();

      socket.receive(
        jsonEncode(<String, Object?>{
          'type': 'device_action',
          'action': 'start_interpreter',
          'self_language': 'hu',
          'partner_language': 'en',
        }),
      );
      for (int i = 0; i < 4; i++) {
        await support.settle();
      }

      // The microphone and the socket are released before anything else opens.
      expect(socket.closeCalls, greaterThanOrEqualTo(1));
      expect(microphone.stopCalls, greaterThanOrEqualTo(1));
      expect(controller.state.phase, VoicePhase.idle);
      expect(
        controller.state.interpreterLaunch,
        const InterpreterLaunch(selfLanguage: 'hu', partnerLanguage: 'en'),
      );

      controller.clearInterpreterLaunch();
      expect(controller.state.interpreterLaunch, isNull);
      controller.dispose();
    });
  });

  group('ConversationController', () {
    const AppConfig config = AppConfig(
      environment: AppEnvironment.development,
      apiBaseUrl: 'http://127.0.0.1:8000',
    );

    String frame(String event, Map<String, Object?> data) =>
        'event: $event\ndata: ${jsonEncode(data)}\n\n';

    PulseApiClient server() {
      final String stream = <String>[
        frame('device_action', <String, Object?>{
          'action': 'start_interpreter',
          'partner_language': 'de',
        }),
        frame('response_started', <String, Object?>{}),
        frame('text_delta', <String, Object?>{
          'text': 'Opening the interpreter.',
        }),
        frame('response_completed', <String, Object?>{}),
      ].join();
      final MockClient mock = MockClient.streaming(
        (http.BaseRequest request, http.ByteStream body) async {
          final bool created = request.url.path.endsWith('/v1/conversations');
          return http.StreamedResponse(
            Stream<List<int>>.value(
              utf8.encode(created ? '{"id":"conv-1"}' : stream),
            ),
            created ? 201 : 200,
          );
        },
      );
      return PulseApiClient(config: config, httpClient: mock);
    }

    testWidgets('the screen opens the interpreter on top, with the languages',
        (WidgetTester tester) async {
      await tester.pumpWidget(
        ProviderScope(
          overrides: <Override>[
            pulseApiClientProvider.overrideWithValue(server()),
          ],
          child: MaterialApp(
            home: const ConversationScreen(),
            routes: <String, WidgetBuilder>{
              AppRoutes.interpreter: (BuildContext context) {
                final Object? arguments =
                    ModalRoute.of(context)?.settings.arguments;
                return Scaffold(body: Text('interpreter opened: $arguments'));
              },
            },
          ),
        ),
      );

      await tester.enterText(find.byType(TextField), 'tolmács németre');
      await tester.tap(find.widgetWithIcon(IconButton, Icons.arrow_upward));
      for (int i = 0; i < 6; i++) {
        await tester.pump(const Duration(milliseconds: 100));
      }

      expect(find.textContaining('interpreter opened'), findsOneWidget);
      // Pushed on top, not in place of it: the conversation is still there,
      // under the interpreter, which is why the lookup includes what is
      // offstage.
      expect(
        find.byType(ConversationScreen, skipOffstage: false),
        findsOneWidget,
      );
    });
  });

  group('VoiceScreen', () {
    testWidgets('the interpreter takes its place and the session is released',
        (WidgetTester tester) async {
      final FakeMicrophone microphone = FakeMicrophone();
      final FakeSocket socket = FakeSocket();
      await tester.pumpWidget(
        ProviderScope(
          overrides: <Override>[
            voiceControllerProvider.overrideWith(
              (Ref ref) => VoiceController(
                microphone: microphone,
                player: FakePlayer(),
                socket: socket,
                tokens: StaticAuthTokenProvider('test-access-token'),
                url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
              ),
            ),
          ],
          child: MaterialApp(
            home: const VoiceScreen(autoStart: true),
            routes: <String, WidgetBuilder>{
              AppRoutes.interpreter: (BuildContext context) {
                final Object? arguments =
                    ModalRoute.of(context)?.settings.arguments;
                return Scaffold(body: Text('interpreter opened: $arguments'));
              },
            },
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 50));
      await tester.runAsync<void>(
        () => Future<void>.delayed(const Duration(milliseconds: 20)),
      );
      await tester.pump(const Duration(milliseconds: 50));

      socket.receive(
        jsonEncode(<String, Object?>{
          'type': 'device_action',
          'action': 'start_interpreter',
          'partner_language': 'en',
        }),
      );
      for (int i = 0; i < 4; i++) {
        await tester.runAsync<void>(
          () => Future<void>.delayed(const Duration(milliseconds: 20)),
        );
        await tester.pump(const Duration(milliseconds: 100));
      }
      await tester.pumpAndSettle();

      expect(find.textContaining('interpreter opened'), findsOneWidget);
      expect(find.byType(VoiceScreen), findsNothing);
      expect(socket.closeCalls, greaterThanOrEqualTo(1));
    });
  });
}
