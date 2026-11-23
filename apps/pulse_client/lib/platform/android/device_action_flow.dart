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
  const DeviceActionFlow(this._actions);

  final DeviceActions? _actions;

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
      case DeviceActionKind.startInterpreter:
        return const DeviceActionResult.failed(
          'Starting the interpreter needs no confirmation.',
        );
    }
  }
}
