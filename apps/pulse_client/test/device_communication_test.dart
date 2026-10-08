import 'dart:convert';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/auth/auth_token_provider.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/conversation/conversation_controller.dart';
import 'package:pulse_client/features/conversation/conversation_state.dart';
import 'package:pulse_client/features/voice/voice_controller.dart';
import 'package:pulse_client/platform/android/device_action_flow.dart';
import 'package:pulse_client/platform/android/device_actions.dart';

import 'voice_controller_test.dart' show FakeMicrophone, FakePlayer, FakeSocket;

/// M12.3: a call or message is held on the screen until the person confirms;
/// only then does the phone's dialer or messaging app open -- and Pulse never
/// calls or sends by itself.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const MethodChannel channel = MethodChannel(DeviceActions.channelName);
  final TestDefaultBinaryMessenger messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  /// A phone with a contact book, recording every method call it saw.
  List<MethodCall> phone({
    Map<String, List<Map<String, String>>> contacts = const {},
    bool contactsAllowed = true,
    bool canOpen = true,
  }) {
    final List<MethodCall> calls = <MethodCall>[];
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
      calls.add(call);
      final Map<Object?, Object?> args = call.arguments as Map<Object?, Object?>;
      switch (call.method) {
        case DeviceActions.lookupContactMethod:
          if (!contactsAllowed) {
            return <String, Object?>{'status': 'permission_required'};
          }
          return <String, Object?>{
            'status': 'ok',
            'matches': contacts[args['name']] ?? <Map<String, String>>[],
          };
        case DeviceActions.dialMethod:
        case DeviceActions.composeSmsMethod:
          return canOpen;
        default:
          return null;
      }
    });
    return calls;
  }

  DeviceActions actions() => DeviceActions(channel: channel, supported: true);

  group('DeviceActionRequest.fromPayload', () {
    test('decodes a call and a message with their confirmation flag', () {
      final DeviceActionRequest? call = DeviceActionRequest.fromPayload(
        <String, dynamic>{
          'action': 'call',
          'contact': 'Anya',
          'requires_confirmation': true,
        },
      );
      expect(call?.kind, DeviceActionKind.call);
      expect(call?.target, 'Anya');
      expect(call?.requiresConfirmation, isTrue);

      final DeviceActionRequest? sms = DeviceActionRequest.fromPayload(
        <String, dynamic>{
          'action': 'send_message',
          'number': '+36301234567',
          'text': 'késem',
          'requires_confirmation': true,
        },
      );
      expect(sms?.kind, DeviceActionKind.sendMessage);
      expect(sms?.target, '+36301234567');
      expect(sms?.text, 'késem');
    });

    test('rejects a half-filled request', () {
      expect(
        DeviceActionRequest.fromPayload(<String, dynamic>{'action': 'call'}),
        isNull,
      );
      expect(
        DeviceActionRequest.fromPayload(
          <String, dynamic>{'action': 'send_message', 'contact': 'Anya'},
        ),
        isNull,
      );
      expect(
        DeviceActionRequest.fromPayload(<String, dynamic>{'action': 'fax'}),
        isNull,
      );
    });
  });

  group('DeviceActionFlow.perform', () {
    const DeviceActionRequest callAnya = DeviceActionRequest(
      kind: DeviceActionKind.call,
      contact: 'Anya',
      requiresConfirmation: true,
    );

    test('a single contact match opens the dialer', () async {
      final List<MethodCall> calls = phone(
        contacts: <String, List<Map<String, String>>>{
          'Anya': <Map<String, String>>[
            <String, String>{'name': 'Anya', 'number': '+36 30 111 2222'},
          ],
        },
      );

      final DeviceActionResult result =
          await DeviceActionFlow(actions()).perform(callAnya);

      expect(result.done, isTrue);
      expect(result.note, 'Opening the dialer for Anya.');
      expect(
        calls.map((MethodCall c) => c.method).toList(),
        <String>['lookupContact', 'dial'],
      );
      expect(
        (calls.last.arguments as Map<Object?, Object?>)['number'],
        '+36 30 111 2222',
      );
    });

    test('several matches ask the person to choose, then the choice wins',
        () async {
      final List<MethodCall> calls = phone(
        contacts: <String, List<Map<String, String>>>{
          'Anya': <Map<String, String>>[
            <String, String>{'name': 'Anya', 'number': '1'},
            <String, String>{'name': 'Anya (munka)', 'number': '2'},
          ],
        },
      );
      final DeviceActionFlow flow = DeviceActionFlow(actions());

      final DeviceActionResult first = await flow.perform(callAnya);
      expect(first.done, isFalse);
      expect(first.matches.map((ContactMatch m) => m.number), <String>['1', '2']);

      final DeviceActionResult second =
          await flow.perform(callAnya, choice: first.matches.last);
      expect(second.done, isTrue);
      expect(second.note, 'Opening the dialer for Anya (munka).');
      expect(calls.last.method, 'dial');
      expect((calls.last.arguments as Map<Object?, Object?>)['number'], '2');
    });

    test('no match, no permission and no device each say why', () async {
      phone();
      expect(
        (await DeviceActionFlow(actions()).perform(callAnya)).note,
        'I could not find "Anya" in your contacts.',
      );
      phone(contactsAllowed: false);
      expect(
        (await DeviceActionFlow(actions()).perform(callAnya)).note,
        contains('needs access to your contacts'),
      );
      expect(
        (await const DeviceActionFlow(null).perform(callAnya)).note,
        "I can't make calls or send messages from this device.",
      );
    });

    test('a message with a number goes straight to the messaging app',
        () async {
      final List<MethodCall> calls = phone();
      const DeviceActionRequest sms = DeviceActionRequest(
        kind: DeviceActionKind.sendMessage,
        number: '+36301234567',
        text: 'késem',
        requiresConfirmation: true,
      );

      final DeviceActionResult result =
          await DeviceActionFlow(actions()).perform(sms);

      expect(result.done, isTrue);
      expect(calls.single.method, 'composeSms');
      final Map<Object?, Object?> args =
          calls.single.arguments as Map<Object?, Object?>;
      expect(args['number'], '+36301234567');
      expect(args['text'], 'késem');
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
          'action': 'call',
          'contact': 'Anya',
          'requires_confirmation': true,
        }),
        frame('response_started', <String, Object?>{}),
        frame('text_delta', <String, Object?>{'text': 'Felhívjam: Anya?'}),
        frame('response_completed', <String, Object?>{}),
      ].join();
      final MockClient mock = MockClient.streaming(
        (http.BaseRequest request, http.ByteStream body) async {
          final bool create = request.url.path.endsWith('/v1/conversations');
          return http.StreamedResponse(
            Stream<List<int>>.value(
              utf8.encode(create ? '{"id":"conv-1"}' : stream),
            ),
            create ? 201 : 200,
          );
        },
      );
      return PulseApiClient(config: config, httpClient: mock);
    }

    List<String> replies(ConversationController controller) => controller
        .state.turns
        .where((ConversationTurn t) => t.role == TurnRole.assistant)
        .map((ConversationTurn t) => t.text)
        .toList();

    test('a call waits on the screen; confirming opens the dialer', () async {
      final List<MethodCall> calls = phone(
        contacts: <String, List<Map<String, String>>>{
          'Anya': <Map<String, String>>[
            <String, String>{'name': 'Anya', 'number': '+36 30 111 2222'},
          ],
        },
      );
      final ConversationController controller =
          ConversationController(server(), deviceActions: actions());

      await controller.send('hívd fel anyát');
      await Future<void>.delayed(Duration.zero);

      expect(controller.state.pendingAction?.request.target, 'Anya');
      expect(calls, isEmpty);
      expect(replies(controller), <String>['Felhívjam: Anya?']);

      await controller.confirmPendingAction();

      expect(controller.state.pendingAction, isNull);
      expect(calls.last.method, 'dial');
      expect(replies(controller).last, 'Opening the dialer for Anya.');
      controller.dispose();
    });

    test('cancelling touches nothing on the phone', () async {
      final List<MethodCall> calls = phone();
      final ConversationController controller =
          ConversationController(server(), deviceActions: actions());

      await controller.send('hívd fel anyát');
      await Future<void>.delayed(Duration.zero);
      controller.cancelPendingAction();

      expect(controller.state.pendingAction, isNull);
      expect(calls, isEmpty);
      expect(replies(controller).last, 'Cancelled.');
      controller.dispose();
    });
  });

  group('VoiceController', () {
    Future<void> settle() async {
      for (int i = 0; i < 3; i++) {
        await Future<void>.delayed(Duration.zero);
      }
    }

    test('a call frame waits for confirmation on the voice screen too',
        () async {
      final List<MethodCall> calls = phone(
        contacts: <String, List<Map<String, String>>>{
          'Anya': <Map<String, String>>[
            <String, String>{'name': 'Anya', 'number': '+36 30 111 2222'},
          ],
        },
      );
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = VoiceController(
        microphone: FakeMicrophone(),
        player: FakePlayer(),
        socket: socket,
        tokens: StaticAuthTokenProvider('test-access-token'),
        url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
        deviceActions: actions(),
      );
      await controller.start();
      await settle();

      socket.receive(
        jsonEncode(<String, Object?>{
          'type': 'device_action',
          'action': 'call',
          'contact': 'Anya',
          'requires_confirmation': true,
        }),
      );
      await settle();

      expect(controller.state.pendingAction?.request.target, 'Anya');
      expect(calls, isEmpty);

      await controller.confirmPendingAction();

      expect(controller.state.pendingAction, isNull);
      expect(controller.state.errorMessage, isNull);
      expect(calls.last.method, 'dial');
      controller.dispose();
    });
  });
}
