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

/// A question about the schedule (Step 2): the server asks the phone to read the
/// calendar for a window, the phone reads it only when the person allows, and
/// what it found goes back for one answer that is shown and stored nowhere.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const MethodChannel channel = MethodChannel(DeviceActions.channelName);
  final TestDefaultBinaryMessenger messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  DeviceActions actions() => DeviceActions(channel: channel, supported: true);

  /// A phone whose calendar answers [reply], recording every call it saw.
  List<MethodCall> phone(Object? reply) {
    final List<MethodCall> calls = <MethodCall>[];
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
      calls.add(call);
      return reply;
    });
    return calls;
  }

  Map<Object?, Object?> args(MethodCall call) =>
      call.arguments as Map<Object?, Object?>;

  // Tuesday 24 November 2026, as the phone's own calendar would report it.
  final DateTime day = DateTime(2026, 11, 24);
  final Map<String, Object?> timed = <String, Object?>{
    'title': 'Fogorvos',
    'begin': DateTime(2026, 11, 24, 10).millisecondsSinceEpoch,
    'end': DateTime(2026, 11, 24, 11).millisecondsSinceEpoch,
    'allDay': false,
    'location': 'Rendelő',
  };
  final Map<String, Object?> allDay = <String, Object?>{
    'title': 'Szabadnap',
    'begin': DateTime.utc(2026, 11, 24).millisecondsSinceEpoch,
    'end': DateTime.utc(2026, 11, 25).millisecondsSinceEpoch,
    'allDay': true,
    'location': '',
  };
  final Map<String, Object?> okReply = <String, Object?>{
    'status': 'ok',
    'entries': <Object?>[timed, allDay],
  };

  Map<String, dynamic> payload({
    String? queryId = 'q-1',
    String? from = '2026-11-24',
    String? to = '2026-11-24',
    bool ask = false,
  }) =>
      <String, dynamic>{
        'action': 'read_calendar',
        if (queryId != null) 'query_id': queryId,
        if (from != null) 'from_date': from,
        if (to != null) 'to_date': to,
        if (ask) 'requires_confirmation': true,
      };

  group('DeviceActionRequest.fromPayload', () {
    test('a read decodes with its window and its one-use id', () {
      final DeviceActionRequest? request = DeviceActionRequest.fromPayload(
        payload(to: '2026-11-26', ask: true),
      );

      expect(request?.kind, DeviceActionKind.readCalendar);
      expect(request?.queryId, 'q-1');
      expect(request?.fromDate, DateTime(2026, 11, 24));
      expect(request?.toDate, DateTime(2026, 11, 26));
      expect(request?.requiresConfirmation, isTrue);
    });

    test('with no question flag the phone may read straight away', () {
      final DeviceActionRequest? request =
          DeviceActionRequest.fromPayload(payload());

      expect(request?.requiresConfirmation, isFalse);
    });

    test('a fortnight is allowed, across a clock change', () {
      final DeviceActionRequest? request = DeviceActionRequest.fromPayload(
        payload(from: '2026-10-20', to: '2026-11-02'),
      );

      expect(request?.kind, DeviceActionKind.readCalendar);
    });

    test('anything unsound is refused', () {
      for (final Map<String, dynamic> bad in <Map<String, dynamic>>[
        payload(queryId: null),
        payload(queryId: '  '),
        payload(queryId: 'x' * 65),
        payload(from: null),
        payload(to: null),
        payload(from: 'holnap'),
        payload(from: '2026-11-24T10:00'),
        payload(from: '2026-02-30', to: '2026-03-01'),
        payload(from: '2026-11-26', to: '2026-11-24'),
        payload(from: '2026-10-20', to: '2026-11-03'),
      ]) {
        expect(DeviceActionRequest.fromPayload(bad), isNull, reason: '$bad');
      }
    });
  });

  group('DeviceActions.readCalendar', () {
    test('asks for the whole window, midnight to midnight, and decodes the entries',
        () async {
      final List<MethodCall> calls = phone(okReply);

      final CalendarLookup lookup = await actions().readCalendar(
        day,
        DateTime(2026, 11, 26),
      );

      expect(lookup.status, CalendarLookupStatus.ok);
      expect(calls.single.method, DeviceActions.readCalendarMethod);
      expect(
        args(calls.single)['begin'],
        '${DateTime(2026, 11, 24).millisecondsSinceEpoch}',
      );
      expect(
        args(calls.single)['end'],
        '${DateTime(2026, 11, 27).millisecondsSinceEpoch}',
      );
      expect(lookup.entries.map((CalendarEntry e) => e.toJson()), <Object?>[
        <String, Object?>{
          'title': 'Fogorvos',
          'start': '2026-11-24T10:00',
          'end': '2026-11-24T11:00',
          'all_day': false,
          'location': 'Rendelő',
        },
        <String, Object?>{
          'title': 'Szabadnap',
          'start': '2026-11-24T00:00',
          'end': '2026-11-25T00:00',
          'all_day': true,
          'location': '',
        },
      ]);
    });

    test('an all-day entry keeps the day it is on, not a shifted one', () async {
      phone(<String, Object?>{
        'status': 'ok',
        'entries': <Object?>[allDay],
      });

      final CalendarLookup lookup = await actions().readCalendar(day, day);

      expect(lookup.entries.single.start, DateTime(2026, 11, 24));
      expect(lookup.entries.single.end, DateTime(2026, 11, 25));
    });

    test('an entry without usable times is dropped', () async {
      phone(<String, Object?>{
        'status': 'ok',
        'entries': <Object?>[
          <String, Object?>{'title': 'x', 'begin': 'soon', 'end': 1},
          'not an entry',
          null,
          timed,
        ],
      });

      final CalendarLookup lookup = await actions().readCalendar(day, day);

      expect(lookup.entries.map((CalendarEntry e) => e.title), <String>['Fogorvos']);
    });

    test('no more than fifty come back', () async {
      phone(<String, Object?>{
        'status': 'ok',
        'entries': <Object?>[for (int i = 0; i < 80; i++) timed],
      });

      final CalendarLookup lookup = await actions().readCalendar(day, day);

      expect(lookup.entries, hasLength(DeviceActions.maxCalendarEntries));
    });

    test('a permission the person refused is reported as such', () async {
      phone(<String, Object?>{'status': 'permission_required'});

      final CalendarLookup lookup = await actions().readCalendar(day, day);

      expect(lookup.status, CalendarLookupStatus.permissionRequired);
      expect(lookup.entries, isEmpty);
    });

    test('anything else is "unavailable", never an exception', () async {
      for (final Object? reply in <Object?>[
        null,
        <String, Object?>{'status': 'unavailable'},
        <String, Object?>{'status': 'whatever'},
        <String, Object?>{},
      ]) {
        phone(reply);

        final CalendarLookup lookup = await actions().readCalendar(day, day);

        expect(lookup.status, CalendarLookupStatus.unavailable, reason: '$reply');
      }
    });

    test('where there is no phone channel nothing is asked', () async {
      final List<MethodCall> calls = phone(okReply);

      final CalendarLookup lookup =
          await DeviceActions(channel: channel, supported: false)
              .readCalendar(day, day);

      expect(lookup.status, CalendarLookupStatus.unavailable);
      expect(calls, isEmpty);
    });

    test('confirming a read as if it were a call does nothing', () async {
      final List<MethodCall> calls = phone(okReply);

      final DeviceActionResult result = await DeviceActionFlow(actions()).perform(
        DeviceActionRequest(
          kind: DeviceActionKind.readCalendar,
          queryId: 'q-1',
          fromDate: day,
          toDate: day,
        ),
      );

      expect(result.done, isFalse);
      expect(calls, isEmpty);
    });
  });

  group('DeviceActionCard for a calendar question', () {
    final DeviceActionRequest request = DeviceActionRequest(
      kind: DeviceActionKind.readCalendar,
      queryId: 'q-1',
      fromDate: DateTime(2026, 11, 24),
      toDate: DateTime(2026, 11, 26),
      requiresConfirmation: true,
    );

    Future<List<bool>> show(
      WidgetTester tester, {
      VoidCallback? onCancel,
    }) async {
      final List<bool> answers = <bool>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: DeviceActionCard(
              pending: PendingDeviceAction(request: request),
              onConfirm: (ContactMatch? choice) {},
              onCancel: onCancel ?? () {},
              onReadCalendar: ({required bool always}) => answers.add(always),
            ),
          ),
        ),
      );
      return answers;
    }

    testWidgets('says what it will read, where it goes, and offers three answers',
        (WidgetTester tester) async {
      await show(tester);

      expect(find.text('Look at your calendar?'), findsOneWidget);
      expect(find.text('2026-11-24 to 2026-11-26'), findsOneWidget);
      expect(
        find.textContaining('AI model for this one answer'),
        findsOneWidget,
      );
      expect(find.textContaining('not stored'), findsOneWidget);
      expect(find.byKey(const Key('device-action-cancel')), findsOneWidget);
      expect(find.byKey(const Key('device-action-calendar-once')), findsOneWidget);
      expect(find.byKey(const Key('device-action-calendar-always')), findsOneWidget);
    });

    testWidgets('once and always are told apart; no is its own answer',
        (WidgetTester tester) async {
      bool declined = false;
      final List<bool> answers = await show(tester, onCancel: () => declined = true);

      await tester.tap(find.byKey(const Key('device-action-calendar-once')));
      await tester.tap(find.byKey(const Key('device-action-calendar-always')));
      expect(answers, <bool>[false, true]);
      expect(declined, isFalse);

      await tester.tap(find.byKey(const Key('device-action-cancel')));
      expect(declined, isTrue);
      expect(answers, hasLength(2));
    });

    testWidgets('where "Always allow" cannot be saved it is not offered',
        (WidgetTester tester) async {
      final List<bool> answers = <bool>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: DeviceActionCard(
              pending: PendingDeviceAction(request: request),
              onConfirm: (ContactMatch? choice) {},
              onCancel: () {},
              onReadCalendar: ({required bool always}) => answers.add(always),
              allowAlways: false,
            ),
          ),
        ),
      );

      expect(find.byKey(const Key('device-action-calendar-always')), findsNothing);
      expect(find.byKey(const Key('device-action-calendar-once')), findsOneWidget);
      expect(find.byKey(const Key('device-action-cancel')), findsOneWidget);

      await tester.tap(find.byKey(const Key('device-action-calendar-once')));
      expect(answers, <bool>[false]);
    });
  });

  group('ConversationController', () {
    const AppConfig config = AppConfig(
      environment: AppEnvironment.development,
      apiBaseUrl: 'http://127.0.0.1:8000',
    );

    String frame(String event, Map<String, Object?> data) =>
        'event: $event\ndata: ${jsonEncode(data)}\n\n';

    http.StreamedResponse reply(String body, [int status = 200]) =>
        http.StreamedResponse(Stream<List<int>>.value(utf8.encode(body)), status);

    const String answer = 'Kedden 10:00-kor fogorvosod van.';

    /// A server that asks for the calendar and, in a second request, answers.
    ({PulseApiClient client, List<Map<String, dynamic>> results, List<String> saved})
        server({
      bool ask = true,
      int permissionStatus = 200,
      String? secondStream,
    }) {
      final List<Map<String, dynamic>> results = <Map<String, dynamic>>[];
      final List<String> saved = <String>[];
      final String first = <String>[
        frame('device_action', <String, Object?>{...payload(ask: ask)}),
        frame('response_started', <String, Object?>{}),
        frame('text_delta', <String, Object?>{'text': 'Megnézem a naptárad.'}),
        frame('response_completed', <String, Object?>{}),
      ].join();
      final String second = secondStream ??
          <String>[
            frame('response_started', <String, Object?>{}),
            frame('text_delta', <String, Object?>{'text': answer}),
            frame('response_completed', <String, Object?>{}),
          ].join();
      final MockClient mock = MockClient.streaming(
        (http.BaseRequest request, http.ByteStream body) async {
          final String path = request.url.path;
          final String text = await body.bytesToString();
          if (path.endsWith('/device-results/stream')) {
            results.add(jsonDecode(text) as Map<String, dynamic>);
            return reply(second);
          }
          if (path.endsWith('/turns/stream')) {
            return reply(first);
          }
          if (path.startsWith('/v1/permissions/')) {
            saved.add('${request.method} $path $text');
            return reply(
              jsonEncode(<String, Object?>{
                'capability': 'CALENDAR',
                'state': 'ALWAYS',
                'purpose': 'x',
                'available': true,
              }),
              permissionStatus,
            );
          }
          if (path.endsWith('/v1/conversations')) {
            return reply('{"id":"conv-1"}', 201);
          }
          return reply('{}', 404);
        },
      );
      return (
        client: PulseApiClient(config: config, httpClient: mock),
        results: results,
        saved: saved,
      );
    }

    List<String> replies(ConversationController controller) => controller
        .state.turns
        .where((ConversationTurn t) => t.role == TurnRole.assistant)
        .map((ConversationTurn t) => t.text)
        .toList();

    Future<void> settle() async {
      for (int i = 0; i < 40; i++) {
        await Future<void>.delayed(Duration.zero);
      }
    }

    test('asked first: the card waits, nothing is read, "allow once" reads and answers',
        () async {
      final List<MethodCall> calls = phone(okReply);
      final s = server();
      final ConversationController controller =
          ConversationController(s.client, deviceActions: actions());

      await controller.send('Mi van holnap a naptáramban?');
      await Future<void>.delayed(Duration.zero);

      expect(
        controller.state.pendingAction?.request.kind,
        DeviceActionKind.readCalendar,
      );
      expect(calls, isEmpty);
      expect(s.results, isEmpty);

      await controller.allowPendingCalendar(always: false);

      expect(controller.state.pendingAction, isNull);
      expect(calls.single.method, DeviceActions.readCalendarMethod);
      expect(
        args(calls.single)['begin'],
        '${DateTime(2026, 11, 24).millisecondsSinceEpoch}',
      );
      expect(
        args(calls.single)['end'],
        '${DateTime(2026, 11, 25).millisecondsSinceEpoch}',
      );
      final Map<String, dynamic> sent = s.results.single;
      expect(sent['query_id'], 'q-1');
      expect(sent['status'], 'ok');
      expect(sent['entries'], hasLength(2));
      expect((sent['entries'] as List<dynamic>).first, <String, Object?>{
        'title': 'Fogorvos',
        'start': '2026-11-24T10:00',
        'end': '2026-11-24T11:00',
        'all_day': false,
        'location': 'Rendelő',
      });
      expect(sent['local_time'], isNotNull);
      expect(s.saved, isEmpty);
      expect(replies(controller).last, answer);
      expect(controller.state.phase, ConversationPhase.ready);
      controller.dispose();
    });

    test('"always allow" saves the permission first, then reads', () async {
      final List<MethodCall> calls = phone(okReply);
      final s = server();
      final ConversationController controller =
          ConversationController(s.client, deviceActions: actions());

      await controller.send('Mi van holnap a naptáramban?');
      await Future<void>.delayed(Duration.zero);
      await controller.allowPendingCalendar(always: true);

      expect(s.saved.single, startsWith('PATCH /v1/permissions/CALENDAR'));
      expect(s.saved.single, contains('ALWAYS'));
      expect(calls.single.method, DeviceActions.readCalendarMethod);
      expect(replies(controller).last, answer);
      controller.dispose();
    });

    test('when "always" cannot be saved it still reads this once, and says so',
        () async {
      final List<MethodCall> calls = phone(okReply);
      final s = server(permissionStatus: 500);
      final ConversationController controller =
          ConversationController(s.client, deviceActions: actions());

      await controller.send('Mi van holnap a naptáramban?');
      await Future<void>.delayed(Duration.zero);
      await controller.allowPendingCalendar(always: true);

      expect(calls.single.method, DeviceActions.readCalendarMethod);
      expect(
        replies(controller),
        contains('I could not save "Always allow", so I will ask again next time.'),
      );
      expect(replies(controller).last, answer);
      controller.dispose();
    });

    test('allowed for good: no card, the phone reads and the answer follows',
        () async {
      final List<MethodCall> calls = phone(okReply);
      final s = server(ask: false);
      final ConversationController controller =
          ConversationController(s.client, deviceActions: actions());

      await controller.send('Mi van holnap a naptáramban?');
      await settle();

      expect(controller.state.pendingAction, isNull);
      expect(calls.single.method, DeviceActions.readCalendarMethod);
      expect(s.results.single['status'], 'ok');
      expect(replies(controller).last, answer);
      controller.dispose();
    });

    test('no: the phone is never asked, and the server hears it was declined',
        () async {
      final List<MethodCall> calls = phone(okReply);
      final s = server(
        secondStream: <String>[
          frame('response_started', <String, Object?>{}),
          frame('text_delta', <String, Object?>{'text': 'Rendben, nem nézem meg.'}),
          frame('response_completed', <String, Object?>{}),
        ].join(),
      );
      final ConversationController controller =
          ConversationController(s.client, deviceActions: actions());

      await controller.send('Mi van holnap a naptáramban?');
      await Future<void>.delayed(Duration.zero);
      controller.cancelPendingAction();
      await settle();

      expect(calls, isEmpty);
      expect(controller.state.pendingAction, isNull);
      expect(s.results.single['status'], 'denied');
      expect(s.results.single['entries'], isEmpty);
      expect(replies(controller).last, 'Rendben, nem nézem meg.');
      controller.dispose();
    });

    test('a refused phone permission goes to the server as such', () async {
      phone(<String, Object?>{'status': 'permission_required'});
      final s = server();
      final ConversationController controller =
          ConversationController(s.client, deviceActions: actions());

      await controller.send('Mi van holnap a naptáramban?');
      await Future<void>.delayed(Duration.zero);
      await controller.allowPendingCalendar(always: false);

      expect(s.results.single['status'], 'permission_required');
      expect(s.results.single['entries'], isEmpty);
      controller.dispose();
    });

    test('a phone with no calendar says "unavailable"', () async {
      final s = server();
      final ConversationController controller =
          ConversationController(s.client);

      await controller.send('Mi van holnap a naptáramban?');
      await Future<void>.delayed(Duration.zero);
      await controller.allowPendingCalendar(always: false);

      expect(s.results.single['status'], 'unavailable');
      controller.dispose();
    });

    test('an error from the server is a line of its own, and the chat stays usable',
        () async {
      phone(okReply);
      final s = server(
        secondStream: frame('error', <String, Object?>{
          'code': 'VALIDATION_ERROR',
          'message': 'That calendar request has expired. Ask again.',
        }),
      );
      final ConversationController controller =
          ConversationController(s.client, deviceActions: actions());

      await controller.send('Mi van holnap a naptáramban?');
      await Future<void>.delayed(Duration.zero);
      await controller.allowPendingCalendar(always: false);

      expect(controller.state.phase, ConversationPhase.ready);
      expect(controller.state.errorMessage, isNull);
      expect(replies(controller).last, isNotEmpty);
      expect(controller.state.canSend, isTrue);
      controller.dispose();
    });

    test('answering with nothing pending does nothing', () async {
      final List<MethodCall> calls = phone(okReply);
      final s = server();
      final ConversationController controller =
          ConversationController(s.client, deviceActions: actions());

      await controller.allowPendingCalendar(always: true);

      expect(calls, isEmpty);
      expect(s.results, isEmpty);
      expect(s.saved, isEmpty);
      controller.dispose();
    });
  });

  group('VoiceController', () {
    VoiceController voice(FakeSocket socket) => VoiceController(
          microphone: FakeMicrophone(),
          player: FakePlayer(),
          socket: socket,
          tokens: StaticAuthTokenProvider('test-access-token'),
          url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
          deviceActions: actions(),
        );

    Future<void> settle() async {
      for (int i = 0; i < 8; i++) {
        await Future<void>.delayed(Duration.zero);
      }
    }

    void receiveAction(FakeSocket socket, {bool ask = false}) => socket.receive(
          jsonEncode(<String, Object?>{
            'type': 'device_action',
            ...payload(ask: ask),
          }),
        );

    void receiveState(FakeSocket socket, String state) => socket.receive(
          jsonEncode(<String, Object?>{'type': 'session_state', 'state': state}),
        );

    List<Map<String, Object?>> results(FakeSocket socket) => socket.controls
        .where((Map<String, Object?> m) => m['type'] == 'device_result')
        .toList();

    test('with no question to ask, it reads once the reply has been heard and answers on the socket',
        () async {
      final List<MethodCall> calls = phone(okReply);
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = voice(socket);
      await controller.start();
      await settle();

      receiveAction(socket);
      await settle();

      // Held: the reply that announced the question is still being heard.
      expect(calls, isEmpty);
      expect(results(socket), isEmpty);
      expect(controller.state.pendingAction, isNull);

      receiveState(socket, 'LISTENING');
      await settle();

      expect(calls, hasLength(1));
      final List<Map<String, Object?>> sent = results(socket);
      expect(sent, hasLength(1));
      expect(sent.single['query_id'], 'q-1');
      expect(sent.single['status'], 'ok');
      final List<Object?> entries = sent.single['entries']! as List<Object?>;
      expect(entries, hasLength(2));
      expect((entries.first! as Map<String, Object?>)['title'], 'Fogorvos');
      expect(controller.state.errorMessage, isNull);
      controller.dispose();
    });

    test('a question is asked first, and the phone reads only on yes', () async {
      final List<MethodCall> calls = phone(okReply);
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = voice(socket);
      await controller.start();
      await settle();

      receiveAction(socket, ask: true);
      receiveState(socket, 'LISTENING');
      await settle();

      expect(controller.state.pendingAction?.request.kind, DeviceActionKind.readCalendar);
      expect(calls, isEmpty);
      expect(results(socket), isEmpty);

      await controller.allowPendingCalendar();
      await settle();

      expect(controller.state.pendingAction, isNull);
      expect(calls, hasLength(1));
      expect(results(socket).single['status'], 'ok');
      controller.dispose();
    });

    test('saying no tells the server, which answers aloud, and reads nothing', () async {
      final List<MethodCall> calls = phone(okReply);
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = voice(socket);
      await controller.start();
      await settle();

      receiveAction(socket, ask: true);
      receiveState(socket, 'LISTENING');
      await settle();

      controller.cancelPendingAction();
      await settle();

      expect(controller.state.pendingAction, isNull);
      expect(calls, isEmpty);
      final List<Map<String, Object?>> sent = results(socket);
      expect(sent, hasLength(1));
      expect(sent.single['query_id'], 'q-1');
      expect(sent.single['status'], 'denied');
      expect(sent.single['entries'], isEmpty);
      controller.dispose();
    });

    test('a phone with no calendar to offer says so rather than staying silent', () async {
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = VoiceController(
        microphone: FakeMicrophone(),
        player: FakePlayer(),
        socket: socket,
        tokens: StaticAuthTokenProvider('test-access-token'),
        url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
      );
      await controller.start();
      await settle();

      receiveAction(socket);
      receiveState(socket, 'LISTENING');
      await settle();

      expect(results(socket).single['status'], 'unavailable');
      controller.dispose();
    });

    test('nothing is sent for an answer the session no longer wants', () async {
      phone(okReply);
      final FakeSocket socket = FakeSocket();
      final VoiceController controller = voice(socket);
      await controller.start();
      await settle();

      receiveAction(socket, ask: true);
      receiveState(socket, 'LISTENING');
      await settle();
      await controller.stop();
      await controller.allowPendingCalendar();
      await settle();

      expect(results(socket), isEmpty);
      controller.dispose();
    });
  });
}
