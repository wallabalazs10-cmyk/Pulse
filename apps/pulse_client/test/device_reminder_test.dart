import 'dart:convert';

import 'package:flutter/material.dart';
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
import 'package:pulse_client/platform/android/device_action_card.dart';
import 'package:pulse_client/platform/android/device_action_flow.dart';
import 'package:pulse_client/platform/android/device_actions.dart';

import 'voice_controller_test.dart' show FakeMicrophone, FakePlayer, FakeSocket;

/// A plain reminder is a question: where should it go? The phone is asked
/// nothing until the person taps the calendar, the timer or the alarm.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const MethodChannel channel = MethodChannel(DeviceActions.channelName);
  final TestDefaultBinaryMessenger messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  /// A phone with a calendar and a clock, recording every method call it saw.
  List<MethodCall> phone({bool canOpen = true}) {
    final List<MethodCall> calls = <MethodCall>[];
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
      calls.add(call);
      return canOpen;
    });
    return calls;
  }

  DeviceActions actions() => DeviceActions(channel: channel, supported: true);

  const String reminderStart = '2026-11-24T15:00';
  final DateTime start = DateTime(2026, 11, 24, 15);
  final DeviceActionRequest reminder = DeviceActionRequest(
    kind: DeviceActionKind.createReminder,
    title: 'fogorvos',
    start: start,
    requiresConfirmation: true,
  );

  Map<Object?, Object?> args(MethodCall call) =>
      call.arguments as Map<Object?, Object?>;

  group('DeviceActionRequest.fromPayload', () {
    test('a create_reminder decodes, and is always a question', () {
      final DeviceActionRequest? request = DeviceActionRequest.fromPayload(
        <String, dynamic>{
          'action': 'create_reminder',
          'title': 'fogorvos',
          'start': reminderStart,
        },
      );

      expect(request?.kind, DeviceActionKind.createReminder);
      expect(request?.title, 'fogorvos');
      expect(request?.start, start);
      expect(request?.start?.isUtc, isFalse);
      // Held for the person even when the payload forgot to say so.
      expect(request?.requiresConfirmation, isTrue);
    });

    test('a reminder with no title, or no moment on the wall clock, is refused',
        () {
      for (final Map<String, dynamic> payload in <Map<String, dynamic>>[
        <String, dynamic>{'action': 'create_reminder', 'start': reminderStart},
        <String, dynamic>{
          'action': 'create_reminder',
          'title': '  ',
          'start': reminderStart,
        },
        <String, dynamic>{'action': 'create_reminder', 'title': 'x'},
        <String, dynamic>{
          'action': 'create_reminder',
          'title': 'x',
          'start': 'tomorrow',
        },
        <String, dynamic>{
          'action': 'create_reminder',
          'title': 'x',
          'start': '2026-11-24T15:00:00Z',
        },
      ]) {
        expect(DeviceActionRequest.fromPayload(payload), isNull, reason: '$payload');
      }
    });
  });

  group('DeviceActionFlow.placeReminder', () {
    // Two hours before the reminder.
    DateTime twoHoursBefore() => DateTime(2026, 11, 24, 13);

    test('the calendar opens on a new entry of the default length', () async {
      final List<MethodCall> calls = phone();

      final DeviceActionResult result =
          await DeviceActionFlow(actions(), now: twoHoursBefore)
              .placeReminder(reminder, ReminderDestination.calendar);

      expect(result.done, isTrue);
      expect(result.note, 'Opening your calendar.');
      expect(calls.single.method, DeviceActions.createEventMethod);
      final Map<Object?, Object?> sent = args(calls.single);
      expect(sent['title'], 'fogorvos');
      expect(sent['begin'], '${start.millisecondsSinceEpoch}');
      expect(
        sent['end'],
        '${start.add(const Duration(minutes: 60)).millisecondsSinceEpoch}',
      );
    });

    test('a timer runs for the time left', () async {
      final List<MethodCall> calls = phone();

      final DeviceActionResult result =
          await DeviceActionFlow(actions(), now: twoHoursBefore)
              .placeReminder(reminder, ReminderDestination.timer);

      expect(result.done, isTrue);
      expect(calls.single.method, DeviceActions.setTimerMethod);
      expect(args(calls.single)['seconds'], '7200');
      expect(args(calls.single)['label'], 'fogorvos');
    });

    test('a timer is never shorter than a minute', () async {
      final List<MethodCall> calls = phone();

      await DeviceActionFlow(
        actions(),
        now: () => DateTime(2026, 11, 24, 15, 0, 20),
      ).placeReminder(reminder, ReminderDestination.timer);

      expect(args(calls.single)['seconds'], '60');
    });

    test('an alarm rings at the hour and the minute', () async {
      final List<MethodCall> calls = phone();

      final DeviceActionResult result =
          await DeviceActionFlow(actions(), now: twoHoursBefore)
              .placeReminder(reminder, ReminderDestination.alarm);

      expect(result.done, isTrue);
      expect(result.note, 'Setting the alarm for 15:00.');
      expect(calls.single.method, DeviceActions.setAlarmMethod);
      expect(args(calls.single)['hour'], '15');
      expect(args(calls.single)['minute'], '0');
      expect(args(calls.single)['label'], 'fogorvos');
    });

    test('beyond a day the clock is refused and the phone is not asked',
        () async {
      final List<MethodCall> calls = phone();
      final DeviceActionFlow flow = DeviceActionFlow(
        actions(),
        now: () => DateTime(2026, 11, 22, 17, 43),
      );

      final DeviceActionResult timer =
          await flow.placeReminder(reminder, ReminderDestination.timer);
      final DeviceActionResult alarm =
          await flow.placeReminder(reminder, ReminderDestination.alarm);

      expect(timer.done, isFalse);
      expect(alarm.done, isFalse);
      expect(timer.note, contains('calendar'));
      expect(alarm.note, contains('calendar'));
      expect(calls, isEmpty);
    });

    test('a phone that cannot open the calendar says so', () async {
      phone(canOpen: false);

      final DeviceActionResult result =
          await DeviceActionFlow(actions(), now: twoHoursBefore)
              .placeReminder(reminder, ReminderDestination.calendar);

      expect(result.done, isFalse);
      expect(result.note, 'I could not open the calendar.');
    });

    test('with no device channel nothing is attempted', () async {
      final DeviceActionResult result = await const DeviceActionFlow(null)
          .placeReminder(reminder, ReminderDestination.calendar);

      expect(result.done, isFalse);
      expect(result.note, isNotNull);
    });

    test('anything but a reminder is not placed', () async {
      final List<MethodCall> calls = phone();

      final DeviceActionResult result =
          await DeviceActionFlow(actions(), now: twoHoursBefore).placeReminder(
        const DeviceActionRequest(kind: DeviceActionKind.call, contact: 'Anya'),
        ReminderDestination.calendar,
      );

      expect(result.done, isFalse);
      expect(calls, isEmpty);
    });

    test('confirming a reminder as if it were a call does nothing', () async {
      final List<MethodCall> calls = phone();

      final DeviceActionResult result =
          await DeviceActionFlow(actions()).perform(reminder);

      expect(result.done, isFalse);
      expect(calls, isEmpty);
    });
  });

  group('reachesClock', () {
    final DateTime now = DateTime(2026, 11, 22, 17, 43);

    test('a day ahead, to the minute, still fits; a minute more does not', () {
      expect(DeviceActionFlow.reachesClock(DateTime(2026, 11, 23, 17, 43), now), isTrue);
      expect(DeviceActionFlow.reachesClock(DateTime(2026, 11, 23, 17, 44), now), isFalse);
    });

    test('a moment just gone still fits', () {
      expect(DeviceActionFlow.reachesClock(DateTime(2026, 11, 22, 17, 40), now), isTrue);
    });
  });

  group('DeviceActionCard for a reminder', () {
    PendingDeviceAction pending() => PendingDeviceAction(request: reminder);

    Future<List<ReminderDestination>> show(
      WidgetTester tester, {
      required DateTime now,
      VoidCallback? onCancel,
    }) async {
      final List<ReminderDestination> placed = <ReminderDestination>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: DeviceActionCard(
              pending: pending(),
              onConfirm: (ContactMatch? choice) {},
              onCancel: onCancel ?? () {},
              onPlace: placed.add,
              now: () => now,
            ),
          ),
        ),
      );
      return placed;
    }

    testWidgets('within a day it offers calendar, timer, alarm and cancel',
        (WidgetTester tester) async {
      final List<ReminderDestination> placed =
          await show(tester, now: DateTime(2026, 11, 24, 13));

      expect(find.text('Where should I put "fogorvos"?'), findsOneWidget);
      expect(find.text('2026-11-24 15:00'), findsOneWidget);
      expect(find.byKey(const Key('device-action-place-calendar')), findsOneWidget);
      expect(find.byKey(const Key('device-action-place-timer')), findsOneWidget);
      expect(find.byKey(const Key('device-action-place-alarm')), findsOneWidget);
      expect(find.byKey(const Key('device-action-cancel')), findsOneWidget);

      await tester.tap(find.byKey(const Key('device-action-place-timer')));
      await tester.tap(find.byKey(const Key('device-action-place-alarm')));
      await tester.tap(find.byKey(const Key('device-action-place-calendar')));

      expect(placed, <ReminderDestination>[
        ReminderDestination.timer,
        ReminderDestination.alarm,
        ReminderDestination.calendar,
      ]);
    });

    testWidgets('beyond a day the clock buttons are gone and the calendar stays',
        (WidgetTester tester) async {
      await show(tester, now: DateTime(2026, 11, 22, 17, 43));

      expect(find.byKey(const Key('device-action-place-calendar')), findsOneWidget);
      expect(find.byKey(const Key('device-action-place-timer')), findsNothing);
      expect(find.byKey(const Key('device-action-place-alarm')), findsNothing);
      expect(find.byKey(const Key('device-action-cancel')), findsOneWidget);
    });

    testWidgets('cancel is answered without placing anything',
        (WidgetTester tester) async {
      bool cancelled = false;
      final List<ReminderDestination> placed = await show(
        tester,
        now: DateTime(2026, 11, 24, 13),
        onCancel: () => cancelled = true,
      );

      await tester.tap(find.byKey(const Key('device-action-cancel')));

      expect(cancelled, isTrue);
      expect(placed, isEmpty);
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
          'action': 'create_reminder',
          'title': 'fogorvos',
          'start': reminderStart,
          'requires_confirmation': true,
        }),
        frame('response_started', <String, Object?>{}),
        frame('text_delta', <String, Object?>{
          'text': 'Hová tegyem: fogorvos, november 24., kedd 15:00?',
        }),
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

    test('the question waits on the screen; the calendar answer opens it',
        () async {
      final List<MethodCall> calls = phone();
      final ConversationController controller =
          ConversationController(server(), deviceActions: actions());

      await controller.send('emlékeztess a fogorvosra');
      await Future<void>.delayed(Duration.zero);

      expect(
        controller.state.pendingAction?.request.kind,
        DeviceActionKind.createReminder,
      );
      expect(calls, isEmpty);

      await controller.placePendingReminder(ReminderDestination.calendar);

      expect(controller.state.pendingAction, isNull);
      expect(calls.single.method, DeviceActions.createEventMethod);
      expect(replies(controller).last, 'Opening your calendar.');
      controller.dispose();
    });

    test('cancelling touches nothing on the phone', () async {
      final List<MethodCall> calls = phone();
      final ConversationController controller =
          ConversationController(server(), deviceActions: actions());

      await controller.send('emlékeztess a fogorvosra');
      await Future<void>.delayed(Duration.zero);
      controller.cancelPendingAction();

      expect(controller.state.pendingAction, isNull);
      expect(calls, isEmpty);
      expect(replies(controller).last, 'Cancelled.');
      controller.dispose();
    });

    test('answering with nothing pending does nothing', () async {
      final List<MethodCall> calls = phone();
      final ConversationController controller =
          ConversationController(server(), deviceActions: actions());

      await controller.placePendingReminder(ReminderDestination.calendar);

      expect(calls, isEmpty);
      controller.dispose();
    });
  });

  group('VoiceController', () {
    Future<void> settle() async {
      for (int i = 0; i < 3; i++) {
        await Future<void>.delayed(Duration.zero);
      }
    }

    VoiceController build(FakeSocket socket) => VoiceController(
          microphone: FakeMicrophone(),
          player: FakePlayer(),
          socket: socket,
          tokens: StaticAuthTokenProvider('test-access-token'),
          url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
          deviceActions: actions(),
        );

    String reminderFrame() => jsonEncode(<String, Object?>{
          'type': 'device_action',
          'action': 'create_reminder',
          'title': 'fogorvos',
          'start': reminderStart,
          'requires_confirmation': true,
        });

    test('a reminder frame waits on the voice screen; the answer opens the calendar',
        () async {
      final List<MethodCall> calls = phone();
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = build(socket);
      await controller.start();
      await settle();

      socket.receive(reminderFrame());
      await settle();

      expect(
        controller.state.pendingAction?.request.kind,
        DeviceActionKind.createReminder,
      );
      expect(calls, isEmpty);

      await controller.placePendingReminder(ReminderDestination.calendar);

      expect(controller.state.pendingAction, isNull);
      expect(controller.state.errorMessage, isNull);
      expect(calls.single.method, DeviceActions.createEventMethod);
      controller.dispose();
    });

    test('cancelling touches nothing on the phone', () async {
      final List<MethodCall> calls = phone();
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = build(socket);
      await controller.start();
      await settle();

      socket.receive(reminderFrame());
      await settle();
      controller.cancelPendingAction();

      expect(controller.state.pendingAction, isNull);
      expect(calls, isEmpty);
      controller.dispose();
    });
  });
}
