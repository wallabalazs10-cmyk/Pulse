import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/platform/android/device_action_card.dart';
import 'package:pulse_client/platform/android/device_action_flow.dart';
import 'package:pulse_client/platform/android/device_actions.dart';

/// Pulse's own reminder (Step 3): the phone keeps it and rings it itself. The
/// server is not involved, so what is tested here is the Dart half -- the
/// channel call and its answers, the flow that turns an answer into a line for
/// the person, and the fourth button on the reminder card.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const MethodChannel channel = MethodChannel(DeviceActions.channelName);
  final TestDefaultBinaryMessenger messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  DeviceActions actions() => DeviceActions(channel: channel, supported: true);

  /// A phone that answers every call with [reply], recording what it was asked.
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

  // Sunday 22 November 2026, 17:43 -- the evaluation clock.
  final DateTime now = DateTime(2026, 11, 22, 17, 43);
  DateTime clock() => now;
  final DateTime nextTuesday = DateTime(2026, 11, 24, 15);
  final DeviceActionRequest reminder = DeviceActionRequest(
    kind: DeviceActionKind.createReminder,
    title: 'fogorvos',
    start: nextTuesday,
    requiresConfirmation: true,
  );

  group('DeviceActions.scheduleReminder', () {
    test('sends the title and the moment, in milliseconds', () async {
      final List<MethodCall> calls = phone(
        <String, Object?>{'status': 'ok', 'exact': true},
      );

      final ReminderSchedule result =
          await actions().scheduleReminder('fogorvos', nextTuesday);

      expect(calls.single.method, DeviceActions.scheduleReminderMethod);
      expect(args(calls.single)['title'], 'fogorvos');
      expect(args(calls.single)['at'], '${nextTuesday.millisecondsSinceEpoch}');
      expect(result.status, ReminderScheduleStatus.ok);
      expect(result.exact, isTrue);
    });

    test('an approximate alarm is reported as such', () async {
      phone(<String, Object?>{'status': 'ok', 'exact': false});

      final ReminderSchedule result =
          await actions().scheduleReminder('fogorvos', nextTuesday);

      expect(result.status, ReminderScheduleStatus.ok);
      expect(result.exact, isFalse);
    });

    test('a refused notification permission is its own answer', () async {
      phone(<String, Object?>{'status': 'permission_required'});

      final ReminderSchedule result =
          await actions().scheduleReminder('fogorvos', nextTuesday);

      expect(result.status, ReminderScheduleStatus.permissionRequired);
    });

    test('anything else the phone says is unavailable', () async {
      for (final Object? reply in <Object?>[
        <String, Object?>{'status': 'unavailable'},
        <String, Object?>{'status': 'something new'},
        <String, Object?>{},
        null,
      ]) {
        phone(reply);
        final ReminderSchedule result =
            await actions().scheduleReminder('fogorvos', nextTuesday);
        expect(result.status, ReminderScheduleStatus.unavailable, reason: '$reply');
      }
    });

    test('where there is no channel it is unavailable, not an error', () async {
      messenger.setMockMethodCallHandler(channel, null);

      final ReminderSchedule missing =
          await actions().scheduleReminder('fogorvos', nextTuesday);
      final ReminderSchedule unsupported =
          await DeviceActions(channel: channel, supported: false)
              .scheduleReminder('fogorvos', nextTuesday);

      expect(missing.status, ReminderScheduleStatus.unavailable);
      expect(unsupported.status, ReminderScheduleStatus.unavailable);
    });
  });

  group('DeviceActionFlow.placeReminder to Pulse', () {
    test('a reminder days away is set, and the person is told', () async {
      final List<MethodCall> calls = phone(
        <String, Object?>{'status': 'ok', 'exact': true},
      );

      final DeviceActionResult result = await DeviceActionFlow(
        actions(),
        now: clock,
      ).placeReminder(reminder, ReminderDestination.pulse);

      expect(result.done, isTrue);
      expect(result.note, 'I will remind you.');
      expect(calls.single.method, DeviceActions.scheduleReminderMethod);
    });

    test('an approximate alarm says it may be late', () async {
      phone(<String, Object?>{'status': 'ok', 'exact': false});

      final DeviceActionResult result = await DeviceActionFlow(
        actions(),
        now: clock,
      ).placeReminder(reminder, ReminderDestination.pulse);

      expect(result.done, isTrue);
      expect(result.note, contains('a few minutes late'));
    });

    test('without the notification permission it says what is needed', () async {
      phone(<String, Object?>{'status': 'permission_required'});

      final DeviceActionResult result = await DeviceActionFlow(
        actions(),
        now: clock,
      ).placeReminder(reminder, ReminderDestination.pulse);

      expect(result.done, isFalse);
      expect(result.note, contains('notifications'));
    });

    test('a phone that cannot says so', () async {
      phone(<String, Object?>{'status': 'unavailable'});

      final DeviceActionResult result = await DeviceActionFlow(
        actions(),
        now: clock,
      ).placeReminder(reminder, ReminderDestination.pulse);

      expect(result.done, isFalse);
      expect(result.note, 'I could not set that reminder.');
    });

    test('a moment that has passed is refused without asking the phone', () async {
      final List<MethodCall> calls = phone(<String, Object?>{'status': 'ok'});
      final DeviceActionRequest past = DeviceActionRequest(
        kind: DeviceActionKind.createReminder,
        title: 'fogorvos',
        start: DateTime(2026, 11, 22, 9),
        requiresConfirmation: true,
      );

      final DeviceActionResult result = await DeviceActionFlow(
        actions(),
        now: clock,
      ).placeReminder(past, ReminderDestination.pulse);

      expect(result.done, isFalse);
      expect(result.note, contains('passed'));
      expect(calls, isEmpty);
    });

    test('more than a year ahead is refused without asking the phone', () async {
      final List<MethodCall> calls = phone(<String, Object?>{'status': 'ok'});
      final DeviceActionRequest far = DeviceActionRequest(
        kind: DeviceActionKind.createReminder,
        title: 'fogorvos',
        start: DateTime(2028, 1, 5, 9),
        requiresConfirmation: true,
      );

      final DeviceActionResult result = await DeviceActionFlow(
        actions(),
        now: clock,
      ).placeReminder(far, ReminderDestination.pulse);

      expect(result.done, isFalse);
      expect(result.note, contains('a year'));
      expect(calls, isEmpty);
    });

    test('a device with nothing to offer says so', () async {
      final DeviceActionResult result = await DeviceActionFlow(
        null,
        now: clock,
      ).placeReminder(reminder, ReminderDestination.pulse);

      expect(result.done, isFalse);
    });
  });

  group('DeviceActionCard for a reminder', () {
    Future<List<ReminderDestination>> show(
      WidgetTester tester, {
      required DateTime at,
    }) async {
      final List<ReminderDestination> placed = <ReminderDestination>[];
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: DeviceActionCard(
              pending: PendingDeviceAction(request: reminder),
              onConfirm: (ContactMatch? choice) {},
              onCancel: () {},
              onPlace: placed.add,
              now: () => at,
            ),
          ),
        ),
      );
      return placed;
    }

    testWidgets('beyond a day Pulse and the calendar are what is left',
        (WidgetTester tester) async {
      final List<ReminderDestination> placed = await show(tester, at: now);

      expect(find.byKey(const Key('device-action-place-pulse')), findsOneWidget);
      expect(find.byKey(const Key('device-action-place-calendar')), findsOneWidget);
      expect(find.byKey(const Key('device-action-place-timer')), findsNothing);
      expect(find.byKey(const Key('device-action-place-alarm')), findsNothing);

      await tester.tap(find.byKey(const Key('device-action-place-pulse')));
      expect(placed, <ReminderDestination>[ReminderDestination.pulse]);
    });

    testWidgets('within a day Pulse is offered beside the clock',
        (WidgetTester tester) async {
      await show(tester, at: DateTime(2026, 11, 24, 13));

      expect(find.byKey(const Key('device-action-place-pulse')), findsOneWidget);
      expect(find.byKey(const Key('device-action-place-timer')), findsOneWidget);
      expect(find.byKey(const Key('device-action-place-alarm')), findsOneWidget);
    });
  });
}
