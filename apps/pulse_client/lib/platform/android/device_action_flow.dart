import 'package:flutter/foundation.dart' show immutable;

import 'device_actions.dart';

/// A call or message the Brain asked for, waiting for the person's word.
///
/// [matches] is filled when the spoken name fits several contacts; the
/// person then picks one and confirms again.
@immutable
class PendingDeviceAction {
  const PendingDeviceAction({
    required this.request,
    this.matches = const <ContactMatch>[],
  });

  final DeviceActionRequest request;
  final List<ContactMatch> matches;

  PendingDeviceAction withMatches(List<ContactMatch> matches) =>
      PendingDeviceAction(request: request, matches: matches);
}

/// Where a reminder can go: the places the person may name. [pulse] is
/// Pulse's own notification, which the phone keeps and rings itself.
enum ReminderDestination { calendar, timer, alarm, pulse }

/// What came of a confirmed request.
///
/// Exactly one of these holds: [done] with a [note] saying what opened,
/// [matches] asking the person to choose, or a [note] alone saying why
/// nothing happened. The controllers show the note as Pulse's own line.
@immutable
class DeviceActionResult {
  const DeviceActionResult._({
    this.done = false,
    this.matches = const <ContactMatch>[],
    this.note,
  });

  const DeviceActionResult.done(String note) : this._(done: true, note: note);
  const DeviceActionResult.choose(List<ContactMatch> matches)
      : this._(matches: matches);
  const DeviceActionResult.failed(String note) : this._(note: note);

  final bool done;
  final List<ContactMatch> matches;
  final String? note;
}

/// Performs confirmed device actions, the same way on both surfaces.
///
/// Resolving a name goes through the phone's contact book; the number the
/// person said, or the contact they chose, wins over a lookup. Pulse never
/// places the call or sends the message: the dialer or messaging app opens,
/// and the person's own tap there is the final word.
class DeviceActionFlow {
  const DeviceActionFlow(this._actions, {this.now});

  final DeviceActions? _actions;

  /// The person's own clock; tests set it, the phone's is used otherwise.
  final DateTime Function()? now;

  /// The furthest ahead a timer or an alarm can reach: the clock app knows a
  /// time of day and a length, not a date.
  static const Duration clockReach = Duration(hours: 24);

  /// The furthest ahead Pulse's own reminder can be set.
  static const Duration pulseReach = Duration(days: 365);

  /// Whether a reminder at [start] fits the phone's clock (a timer or an
  /// alarm) as well as its calendar.
  static bool reachesClock(DateTime start, DateTime now) {
    final Duration ahead = start.difference(now);
    return ahead <= clockReach;
  }

  /// Puts the reminder [request] where the person chose.
  ///
  /// The calendar opens on a new entry (the person saves it there); the clock
  /// gets a timer for the time left, or an alarm at the hour, but only within
  /// a day -- beyond that the clock cannot hold it and the person is told so
  /// rather than given something that rings at the wrong time.
  Future<DeviceActionResult> placeReminder(
    DeviceActionRequest request,
    ReminderDestination destination,
  ) async {
    final DeviceActions? actions = _actions;
    final DateTime? start = request.start;
    final String title = request.title ?? '';
    if (request.kind != DeviceActionKind.createReminder ||
        start == null ||
        title.isEmpty) {
      return const DeviceActionResult.failed('I could not place that reminder.');
    }
    if (actions == null) {
      return const DeviceActionResult.failed(
        "I can't set reminders on this device.",
      );
    }
    switch (destination) {
      case ReminderDestination.calendar:
        final bool opened = await actions.createEvent(
          DeviceActionRequest(
            kind: DeviceActionKind.createEvent,
            title: title,
            start: start,
            durationMinutes: DeviceActionRequest.defaultEventMinutes,
          ),
        );
        return opened
            ? const DeviceActionResult.done('Opening your calendar.')
            : const DeviceActionResult.failed('I could not open the calendar.');
      case ReminderDestination.timer:
        final DateTime moment = (now ?? DateTime.now)();
        if (!reachesClock(start, moment)) {
          return const DeviceActionResult.failed(
            'A timer reaches a day ahead at most. Put it in your calendar?',
          );
        }
        final int left = start.difference(moment).inSeconds;
        final bool set = await actions.runClock(
          DeviceActionRequest(
            kind: DeviceActionKind.setTimer,
            seconds: left < 60 ? 60 : left,
            label: title,
          ),
        );
        return set
            ? const DeviceActionResult.done('Setting the timer.')
            : const DeviceActionResult.failed(
                "I could not set that in the phone's clock app.",
              );
      case ReminderDestination.pulse:
        final DateTime moment = (now ?? DateTime.now)();
        if (!start.isAfter(moment)) {
          return const DeviceActionResult.failed(
            'That time has already passed.',
          );
        }
        if (start.difference(moment) > pulseReach) {
          return const DeviceActionResult.failed(
            'I can set a reminder up to a year ahead.',
          );
        }
        final ReminderSchedule schedule =
            await actions.scheduleReminder(title, start);
        switch (schedule.status) {
          case ReminderScheduleStatus.ok:
            return DeviceActionResult.done(
              schedule.exact
                  ? 'I will remind you.'
                  : 'I will remind you. It may come a few minutes late.',
            );
          case ReminderScheduleStatus.permissionRequired:
            return const DeviceActionResult.failed(
              'I need to be allowed to show notifications to remind you. '
              'You can allow it in the phone\'s settings.',
            );
          case ReminderScheduleStatus.unavailable:
            return const DeviceActionResult.failed(
              'I could not set that reminder.',
            );
        }
      case ReminderDestination.alarm:
        final DateTime moment = (now ?? DateTime.now)();
        if (!reachesClock(start, moment)) {
          return const DeviceActionResult.failed(
            'An alarm reaches a day ahead at most. Put it in your calendar?',
          );
        }
        final bool set = await actions.runClock(
          DeviceActionRequest(
            kind: DeviceActionKind.setAlarm,
            hour: start.hour,
            minute: start.minute,
            label: title,
          ),
        );
        return set
            ? DeviceActionResult.done(
                'Setting the alarm for '
                '${start.hour.toString().padLeft(2, '0')}:'
                '${start.minute.toString().padLeft(2, '0')}.',
              )
            : const DeviceActionResult.failed(
                "I could not set that in the phone's clock app.",
              );
    }
  }

  Future<DeviceActionResult> perform(
    DeviceActionRequest request, {
    ContactMatch? choice,
  }) async {
    final DeviceActions? actions = _actions;
    if (actions == null) {
      return const DeviceActionResult.failed(
        "I can't make calls or send messages from this device.",
      );
    }
    String? number = request.number ?? choice?.number;
    String who = choice?.name ?? request.target;
    if (number == null) {
      final String contact = request.contact ?? '';
      final ContactLookup lookup = await actions.lookupContact(contact);
      switch (lookup.status) {
        case ContactLookupStatus.permissionRequired:
          return DeviceActionResult.failed(
            'Pulse needs access to your contacts to find "$contact". '
            'Allow it when the phone asks, then tap again.',
          );
        case ContactLookupStatus.none:
          return DeviceActionResult.failed(
            'I could not find "$contact" in your contacts.',
          );
        case ContactLookupStatus.unavailable:
          return const DeviceActionResult.failed(
            'I could not look up your contacts on this device.',
          );
        case ContactLookupStatus.found:
          if (lookup.matches.length > 1) {
            return DeviceActionResult.choose(lookup.matches);
          }
          number = lookup.matches.single.number;
          who = lookup.matches.single.name;
      }
    }
    switch (request.kind) {
      case DeviceActionKind.call:
        return await actions.dial(number)
            ? DeviceActionResult.done('Opening the dialer for $who.')
            : const DeviceActionResult.failed('I could not open the dialer.');
      case DeviceActionKind.sendMessage:
        return await actions.composeSms(number, request.text ?? '')
            ? DeviceActionResult.done('Opening messages for $who.')
            : const DeviceActionResult.failed(
                'I could not open the messaging app.',
              );
      case DeviceActionKind.openApp:
        return const DeviceActionResult.failed(
          'Opening an app needs no confirmation.',
        );
      case DeviceActionKind.setTimer:
      case DeviceActionKind.setAlarm:
        return const DeviceActionResult.failed(
          'A timer or an alarm needs no confirmation.',
        );
      case DeviceActionKind.createEvent:
        return const DeviceActionResult.failed(
          'A calendar entry needs no confirmation.',
        );
      case DeviceActionKind.createReminder:
        return const DeviceActionResult.failed(
          'A reminder needs a place first: calendar, timer or alarm.',
        );
      case DeviceActionKind.startInterpreter:
        return const DeviceActionResult.failed(
          'Starting the interpreter needs no confirmation.',
        );
      case DeviceActionKind.readCalendar:
        return const DeviceActionResult.failed(
          'Reading the calendar is answered by the conversation, not here.',
        );
      case DeviceActionKind.carControl:
        return const DeviceActionResult.failed(
          'A cabin control needs no confirmation.',
        );
    }
  }
}
