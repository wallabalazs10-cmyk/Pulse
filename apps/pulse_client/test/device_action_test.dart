import 'dart:async';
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
import 'package:pulse_client/features/voice/voice_state.dart';
import 'package:pulse_client/platform/android/device_actions.dart';

import 'voice_controller_test.dart' show FakeMicrophone, FakePlayer, FakeSocket;

/// M12.2: the Brain's `device_action` reaches the phone -- decoded from the
/// stream, handed to the `pulse/device` channel, and reported when the phone
/// could not do it -- on both the text and the voice path.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const MethodChannel channel = MethodChannel(DeviceActions.channelName);
  final TestDefaultBinaryMessenger messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  /// A phone that knows [installed] apps and records what it was asked.
  List<String> phone({String? installed}) {
    final List<String> asked = <String>[];
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
      expect(call.method, DeviceActions.openAppMethod);
      asked.add((call.arguments as Map<Object?, Object?>)['name'] as String);
      return installed;
    });
    return asked;
  }

  group('ConversationEvent.decode', () {
    test('open_app becomes a deviceAction carrying the app', () {
      final ConversationEvent? event = ConversationEvent.decode(
        'device_action',
        '{"trace_id":"t","action":"open_app","app":"Spotify"}',
      );
      expect(event?.type, ConversationEventType.deviceAction);
      expect(event?.text, 'Spotify');
    });

    test('other actions and a missing app are ignored', () {
      expect(
        ConversationEvent.decode(
          'device_action',
          '{"action":"call","app":"Spotify"}',
        ),
        isNull,
      );
      expect(
        ConversationEvent.decode('device_action', '{"action":"open_app"}'),
        isNull,
      );
      expect(
        ConversationEvent.decode(
          'device_action',
          '{"action":"open_app","app":""}',
        ),
        isNull,
      );
    });
  });

  group('DeviceActions.openApp', () {
    test('asks the platform and returns the opened label', () async {
      final List<String> asked = phone(installed: 'Spotify');
      final DeviceActions actions =
          DeviceActions(channel: channel, supported: true);

      expect(await actions.openApp('  spotify '), 'Spotify');
      expect(asked, <String>['spotify']);
    });

    test('null when nothing matched, the channel is absent, or unsupported',
        () async {
      phone(installed: null);
      expect(
        await DeviceActions(channel: channel, supported: true)
            .openApp('Nothing'),
        isNull,
      );

      messenger.setMockMethodCallHandler(channel, null);
      expect(
        await DeviceActions(channel: channel, supported: true)
            .openApp('Spotify'),
        isNull,
      );

      final List<String> asked = phone(installed: 'Spotify');
      expect(
        await DeviceActions(channel: channel, supported: false)
            .openApp('Spotify'),
        isNull,
      );
      expect(
        await DeviceActions(channel: channel, supported: true).openApp('  '),
        isNull,
      );
      expect(asked, isEmpty);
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
          'action': 'open_app',
          'app': 'Spotify',
        }),
        frame('response_started', <String, Object?>{}),
        frame('text_delta', <String, Object?>{'text': 'Opening Spotify.'}),
        frame('response_completed', <String, Object?>{}),
      ].join();
      final MockClient mock = MockClient.streaming(
        (http.BaseRequest request, http.ByteStream body) async {
          final String answer = request.url.path.endsWith('/v1/conversations')
              ? '{"id":"conv-1"}'
              : stream;
          return http.StreamedResponse(
            Stream<List<int>>.value(utf8.encode(answer)),
            request.url.path.endsWith('/v1/conversations') ? 201 : 200,
          );
        },
      );
      return PulseApiClient(config: config, httpClient: mock);
    }

    test('opens the app the Brain asked for and keeps the reply', () async {
      final List<String> asked = phone(installed: 'Spotify');
      final ConversationController controller = ConversationController(
        server(),
        deviceActions: DeviceActions(channel: channel, supported: true),
      );

      await controller.send('nyisd meg a spotify-t');
      await Future<void>.delayed(Duration.zero);

      expect(asked, <String>['Spotify']);
      final List<String> replies = controller.state.turns
          .where((ConversationTurn t) => t.role == TurnRole.assistant)
          .map((ConversationTurn t) => t.text)
          .toList();
      expect(replies, <String>['Opening Spotify.']);
      controller.dispose();
    });

    test('says so when the phone has no such app', () async {
      phone(installed: null);
      final ConversationController controller = ConversationController(
        server(),
        deviceActions: DeviceActions(channel: channel, supported: true),
      );

      await controller.send('open spotify');
      await Future<void>.delayed(Duration.zero);

      final List<String> replies = controller.state.turns
          .where((ConversationTurn t) => t.role == TurnRole.assistant)
          .map((ConversationTurn t) => t.text)
          .toList();
      expect(replies, <String>[
        'Opening Spotify.',
        'I could not find an app called "Spotify" on this phone.',
      ]);
      expect(controller.state.phase, ConversationPhase.ready);
      controller.dispose();
    });

    test('without device actions the request is reported, not dropped',
        () async {
      final ConversationController controller = ConversationController(server());

      await controller.send('open spotify');
      await Future<void>.delayed(Duration.zero);

      expect(
        controller.state.turns.last.text,
        "I can't open apps on this device.",
      );
      controller.dispose();
    });
  });

  group('VoiceController', () {
    Future<void> settle() async {
      for (int i = 0; i < 3; i++) {
        await Future<void>.delayed(Duration.zero);
      }
    }

    test('a device_action frame opens the app; a miss is one line, not an error',
        () async {
      final List<String> asked = phone(installed: null);
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = VoiceController(
        microphone: FakeMicrophone(),
        player: FakePlayer(),
        socket: socket,
        tokens: StaticAuthTokenProvider('test-access-token'),
        url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
        deviceActions: DeviceActions(channel: channel, supported: true),
      );
      await controller.start();
      await settle();

      socket.receive(
        jsonEncode(<String, Object?>{
          'type': 'device_action',
          'action': 'open_app',
          'app': 'Spotify',
        }),
      );
      await settle();

      expect(asked, <String>['Spotify']);
      expect(
        controller.state.errorMessage,
        'I could not find an app called "Spotify" on this phone.',
      );
      expect(controller.state.phase, isNot(VoicePhase.error));
      controller.dispose();
    });
  });

  group('clock actions', () {
    test('a timer and an alarm decode from the stream', () {
      final ConversationEvent? timer = ConversationEvent.decode(
        'device_action',
        '{"trace_id":"t","action":"set_timer","seconds":"600"}',
      );
      expect(timer?.type, ConversationEventType.deviceAction);
      expect(timer?.action?.kind, DeviceActionKind.setTimer);
      expect(timer?.action?.seconds, 600);
      expect(timer?.action?.requiresConfirmation, isFalse);

      final ConversationEvent? alarm = ConversationEvent.decode(
        'device_action',
        '{"action":"set_alarm","hour":"6","minute":"30","label":"edzes"}',
      );
      expect(alarm?.action?.kind, DeviceActionKind.setAlarm);
      expect(alarm?.action?.hour, 6);
      expect(alarm?.action?.minute, 30);
      expect(alarm?.action?.label, 'edzes');
    });

    test('incomplete or out-of-range clock actions are ignored', () {
      for (final String payload in <String>[
        '{"action":"set_timer"}',
        '{"action":"set_timer","seconds":"0"}',
        '{"action":"set_timer","seconds":"86401"}',
        '{"action":"set_timer","seconds":"ten"}',
        '{"action":"set_alarm","hour":"6"}',
        '{"action":"set_alarm","hour":"24","minute":"0"}',
        '{"action":"set_alarm","hour":"6","minute":"60"}',
      ]) {
        expect(
          ConversationEvent.decode('device_action', payload),
          isNull,
          reason: payload,
        );
      }
    });

    test('runClock hands a timer and an alarm to the clock channel', () async {
      final List<MethodCall> asked = <MethodCall>[];
      messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
        asked.add(call);
        return true;
      });
      final DeviceActions actions =
          DeviceActions(channel: channel, supported: true);

      expect(
        await actions.runClock(
          const DeviceActionRequest(
            kind: DeviceActionKind.setTimer,
            seconds: 600,
          ),
        ),
        isTrue,
      );
      expect(
        await actions.runClock(
          const DeviceActionRequest(
            kind: DeviceActionKind.setAlarm,
            hour: 6,
            minute: 30,
            label: 'edzes',
          ),
        ),
        isTrue,
      );

      expect(asked.map((MethodCall c) => c.method), <String>[
        DeviceActions.setTimerMethod,
        DeviceActions.setAlarmMethod,
      ]);
      expect(asked[0].arguments, <String, String>{'seconds': '600', 'label': ''});
      expect(asked[1].arguments, <String, String>{
        'hour': '6',
        'minute': '30',
        'label': 'edzes',
      });
    });

    test('runClock says no when the clock cannot be reached', () async {
      messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
        throw PlatformException(code: 'unavailable');
      });
      const DeviceActionRequest timer = DeviceActionRequest(
        kind: DeviceActionKind.setTimer,
        seconds: 60,
      );

      expect(
        await DeviceActions(channel: channel, supported: true).runClock(timer),
        isFalse,
      );
      expect(
        await DeviceActions(channel: channel, supported: false).runClock(timer),
        isFalse,
      );
      expect(
        await DeviceActions(channel: channel, supported: true).runClock(
          const DeviceActionRequest(kind: DeviceActionKind.openApp, app: 'x'),
        ),
        isFalse,
      );
    });
  });

  group('calendar entries', () {
    const String entry =
        '{"trace_id":"t","action":"create_event","title":"Fogorvos",'
        '"start":"2026-11-24T15:00","duration_minutes":"45","place":"Fo utca 3"}';

    test('a create_event decodes with a start on the person\'s own clock', () {
      final DeviceActionRequest? request =
          ConversationEvent.decode('device_action', entry)?.action;

      expect(request?.kind, DeviceActionKind.createEvent);
      expect(request?.title, 'Fogorvos');
      expect(request?.start, DateTime(2026, 11, 24, 15));
      expect(request?.start?.isUtc, isFalse);
      expect(request?.durationMinutes, 45);
      expect(request?.place, 'Fo utca 3');
      expect(request?.requiresConfirmation, isFalse);
    });

    test('a missing length is an hour, an absurd one a day, no place is null',
        () {
      DeviceActionRequest? decode(String extra) => ConversationEvent.decode(
            'device_action',
            '{"action":"create_event","title":"x","start":"2026-11-24T15:00"$extra}',
          )?.action;

      expect(decode('')?.durationMinutes, 60);
      expect(decode(',"duration_minutes":"0"')?.durationMinutes, 60);
      expect(decode(',"duration_minutes":"99999"')?.durationMinutes, 1440);
      expect(decode(',"place":""')?.place, isNull);
    });

    test('an entry without a title, or with a bad or offset start, is ignored',
        () {
      for (final String payload in <String>[
        '{"action":"create_event","start":"2026-11-24T15:00"}',
        '{"action":"create_event","title":"  ","start":"2026-11-24T15:00"}',
        '{"action":"create_event","title":"x"}',
        '{"action":"create_event","title":"x","start":"tomorrow"}',
        '{"action":"create_event","title":"x","start":"2026-11-24T15:00:00Z"}',
        '{"action":"create_event","title":"x","start":"2026-11-24T15:00+01:00"}',
      ]) {
        expect(
          ConversationEvent.decode('device_action', payload),
          isNull,
          reason: payload,
        );
      }
    });

    test('createEvent hands the calendar a title, epoch times and a place',
        () async {
      final List<MethodCall> asked = <MethodCall>[];
      messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
        asked.add(call);
        return true;
      });
      final DateTime start = DateTime(2026, 11, 24, 15);
      final DeviceActionRequest request = DeviceActionRequest(
        kind: DeviceActionKind.createEvent,
        title: 'Fogorvos',
        start: start,
        durationMinutes: 45,
        place: 'Fo utca 3',
      );

      expect(
        await DeviceActions(channel: channel, supported: true)
            .createEvent(request),
        isTrue,
      );

      expect(asked.single.method, DeviceActions.createEventMethod);
      expect(asked.single.arguments, <String, String>{
        'title': 'Fogorvos',
        'begin': '${start.millisecondsSinceEpoch}',
        'end':
            '${start.add(const Duration(minutes: 45)).millisecondsSinceEpoch}',
        'place': 'Fo utca 3',
      });
    });

    test('createEvent says no for a wrong kind, no start, or no calendar',
        () async {
      final List<MethodCall> asked = <MethodCall>[];
      messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
        asked.add(call);
        throw PlatformException(code: 'unavailable');
      });
      final DeviceActionRequest good = DeviceActionRequest(
        kind: DeviceActionKind.createEvent,
        title: 'x',
        start: DateTime(2026, 11, 24, 15),
      );
      final DeviceActions actions =
          DeviceActions(channel: channel, supported: true);

      expect(await actions.createEvent(good), isFalse);
      expect(asked, hasLength(1));
      asked.clear();

      expect(
        await actions.createEvent(
          const DeviceActionRequest(
            kind: DeviceActionKind.createEvent,
            title: 'x',
          ),
        ),
        isFalse,
      );
      expect(
        await actions.createEvent(
          const DeviceActionRequest(kind: DeviceActionKind.openApp, app: 'x'),
        ),
        isFalse,
      );
      expect(
        await DeviceActions(channel: channel, supported: false)
            .createEvent(good),
        isFalse,
      );
      expect(asked, isEmpty);
    });

    test('the conversation reports a calendar that would not open', () async {
      messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
        return false;
      });
      final MockClient mock = MockClient.streaming(
        (http.BaseRequest request, http.ByteStream body) async {
          final bool create = request.url.path.endsWith('/v1/conversations');
          final String answer = create
              ? '{"id":"conv-1"}'
              : 'event: device_action\ndata: $entry\n\n'
                  'event: text_delta\ndata: {"text":"Opening your calendar."}\n\n'
                  'event: response_completed\ndata: {}\n\n';
          return http.StreamedResponse(
            Stream<List<int>>.value(utf8.encode(answer)),
            create ? 201 : 200,
          );
        },
      );
      final ConversationController controller = ConversationController(
        PulseApiClient(
          config: const AppConfig(
            environment: AppEnvironment.development,
            apiBaseUrl: 'http://127.0.0.1:8000',
          ),
          httpClient: mock,
        ),
        deviceActions: DeviceActions(channel: channel, supported: true),
      );

      await controller.send('legyen fogorvos kedden delutan harom orakor');
      await Future<void>.delayed(Duration.zero);

      expect(
        controller.state.turns.last.text,
        'I could not open the calendar.',
      );
      controller.dispose();
    });
  });
}
