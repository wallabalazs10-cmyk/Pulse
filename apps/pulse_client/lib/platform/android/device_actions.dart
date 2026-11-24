import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show immutable, kIsWeb;
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

/// What the Brain asked the phone to do (M12.2 / M12.3, and the clock).
enum DeviceActionKind {
  openApp,
  call,
  sendMessage,
  setTimer,
  setAlarm,
  createEvent,
  createReminder,
  startInterpreter,
}

/// One `device_action` event, decoded.
///
/// [requiresConfirmation] is set by the server for anything that reaches
/// another person; the screens put such a request to the person first and
/// only then hand it to the phone's own dialer or messaging app.
@immutable
class DeviceActionRequest {
  const DeviceActionRequest({
    required this.kind,
    this.app,
    this.contact,
    this.number,
    this.text,
    this.seconds,
    this.hour,
    this.minute,
    this.label,
    this.title,
    this.start,
    this.durationMinutes,
    this.place,
    this.selfLanguage,
    this.partnerLanguage,
    this.requiresConfirmation = false,
  });

  final DeviceActionKind kind;
  final String? app;
  final String? contact;
  final String? number;
  final String? text;

  /// A timer's length, in whole seconds.
  final int? seconds;

  /// An alarm's time on a 24-hour clock.
  final int? hour;
  final int? minute;

  /// A name the person gave the timer or alarm, if any.
  final String? label;

  /// A calendar entry, or a reminder not yet placed: what it is called, when
  /// it starts on the person's own wall clock, how long it runs, and where, if
  /// they said.
  final String? title;
  final DateTime? start;
  final int? durationMinutes;
  final String? place;

  /// For the interpreter: the language codes the person named, if any.
  final String? selfLanguage;
  final String? partnerLanguage;
  final bool requiresConfirmation;

  /// How long an entry runs when the server does not say.
  static const int defaultEventMinutes = 60;

  /// The longest entry the phone is asked for: one day.
  static const int maxEventMinutes = 1440;

  /// Who the call or message is for, as the person named it.
  String get target => contact ?? number ?? '';

  /// Decodes an event payload, or null when it is not one this build handles.
  static DeviceActionRequest? fromPayload(Map<String, dynamic> payload) {
    final Object? action = payload['action'];
    final bool confirm = payload['requires_confirmation'] == true;
    String? field(String key) {
      final Object? value = payload[key];
      return value is String && value.trim().isNotEmpty ? value.trim() : null;
    }

    // The server sends every argument as a string; a number may also arrive
    // as a real number from a future build, and both are accepted.
    int? whole(String key) {
      final Object? value = payload[key];
      if (value is int) {
        return value;
      }
      return value is String ? int.tryParse(value.trim()) : null;
    }

    // A language is a short lower-case code ('hu'); anything else is dropped
    // here, and the interpreter checks the rest against what it can speak.
    String? languageCode(String key) {
      final String? value = field(key)?.toLowerCase();
      return value != null && RegExp(r'^[a-z]{2,3}$').hasMatch(value)
          ? value
          : null;
    }

    // The server names a moment on the person's own clock, without an offset
    // ('2026-11-24T15:00'). Anything that carries an offset or a 'Z' parses as
    // UTC here, and is refused rather than shifted by a guess.
    DateTime? wallClock(String key) {
      final String? value = field(key);
      final DateTime? moment = value == null ? null : DateTime.tryParse(value);
      return moment == null || moment.isUtc ? null : moment;
    }

    switch (action) {
      case 'start_interpreter':
        return DeviceActionRequest(
          kind: DeviceActionKind.startInterpreter,
          selfLanguage: languageCode('self_language'),
          partnerLanguage: languageCode('partner_language'),
        );
      case 'set_timer':
        final int? seconds = whole('seconds');
        return seconds == null || seconds < 1 || seconds > 86400
            ? null
            : DeviceActionRequest(
                kind: DeviceActionKind.setTimer,
                seconds: seconds,
                label: field('label'),
              );
      case 'set_alarm':
        final int? hour = whole('hour');
        final int? minute = whole('minute');
        return hour == null ||
                minute == null ||
                hour < 0 ||
                hour > 23 ||
                minute < 0 ||
                minute > 59
            ? null
            : DeviceActionRequest(
                kind: DeviceActionKind.setAlarm,
                hour: hour,
                minute: minute,
                label: field('label'),
              );
      case 'create_event':
        final String? title = field('title');
        final DateTime? start = wallClock('start');
        final int? length = whole('duration_minutes');
        return title == null || start == null
            ? null
            : DeviceActionRequest(
                kind: DeviceActionKind.createEvent,
                title: title,
                start: start,
                durationMinutes: length == null || length < 1
                    ? defaultEventMinutes
                    : (length > maxEventMinutes ? maxEventMinutes : length),
                place: field('place'),
              );
      case 'create_reminder':
        // A question, never an action: where it goes is the person's to say,
        // so it is held for them whatever the payload claims.
        final String? title = field('title');
        final DateTime? start = wallClock('start');
        return title == null || start == null
            ? null
            : DeviceActionRequest(
                kind: DeviceActionKind.createReminder,
                title: title,
                start: start,
                requiresConfirmation: true,
              );
      case 'open_app':
        final String? app = field('app');
        return app == null
            ? null
            : DeviceActionRequest(kind: DeviceActionKind.openApp, app: app);
      case 'call':
        final String? contact = field('contact');
        final String? number = field('number');
        return contact == null && number == null
            ? null
            : DeviceActionRequest(
                kind: DeviceActionKind.call,
                contact: contact,
                number: number,
                requiresConfirmation: confirm,
              );
      case 'send_message':
        final String? contact = field('contact');
        final String? number = field('number');
        final String? text = field('text');
        return (contact == null && number == null) || text == null
            ? null
            : DeviceActionRequest(
                kind: DeviceActionKind.sendMessage,
                contact: contact,
                number: number,
                text: text,
                requiresConfirmation: confirm,
              );
      default:
        return null;
    }
  }
}

/// A contact-book match for a spoken name.
@immutable
class ContactMatch {
  const ContactMatch({required this.name, required this.number});

  final String name;
  final String number;
}

/// Why a contact lookup produced no usable number.
enum ContactLookupStatus { found, none, permissionRequired, unavailable }

@immutable
class ContactLookup {
  const ContactLookup(this.status, [this.matches = const <ContactMatch>[]]);

  final ContactLookupStatus status;
  final List<ContactMatch> matches;
}

/// Things only the phone can do, asked for by the Brain.
///
/// The server emits a `device_action` event instead of running a tool: it
/// cannot open an app or place a call, and it does not pretend to. This is
/// the Dart end of the `pulse/device` method channel the native
/// `MainActivity` serves.
///
/// Pulse never calls or sends by itself: [dial] opens the phone's dialer and
/// [composeSms] its messaging app with the text filled in, and the person's
/// own tap there is what sends. No CALL_PHONE or SEND_SMS permission exists
/// in this app.
///
/// Where the channel does not exist -- Windows, tests, a build bootstrapped
/// without the templates -- every action answers "could not", never throws.
class DeviceActions {
  DeviceActions({MethodChannel? channel, bool? supported})
      : _channel = channel ?? const MethodChannel(channelName),
        _supported = supported ?? (!kIsWeb && Platform.isAndroid);

  static const String channelName = 'pulse/device';
  static const String openAppMethod = 'openApp';
  static const String dialMethod = 'dial';
  static const String composeSmsMethod = 'composeSms';
  static const String lookupContactMethod = 'lookupContact';
  static const String setTimerMethod = 'setTimer';
  static const String setAlarmMethod = 'setAlarm';
  static const String createEventMethod = 'createEvent';

  final MethodChannel _channel;
  final bool _supported;

  /// Opens the launchable app whose label best matches [name].
  ///
  /// Returns the label of the app that was opened, or null when no app
  /// matched or the platform cannot do it.
  Future<String?> openApp(String name) async {
    final String wanted = name.trim();
    if (!_supported || wanted.isEmpty) {
      return null;
    }
    return _invoke<String>(openAppMethod, <String, String>{'name': wanted});
  }

  /// Opens the dialer with [number] entered. True when the dialer opened.
  Future<bool> dial(String number) async {
    final String wanted = number.trim();
    if (!_supported || wanted.isEmpty) {
      return false;
    }
    return await _invoke<bool>(dialMethod, <String, String>{'number': wanted}) ??
        false;
  }

  /// Opens the messaging app for [number] with [text] filled in.
  Future<bool> composeSms(String number, String text) async {
    final String wanted = number.trim();
    if (!_supported || wanted.isEmpty) {
      return false;
    }
    return await _invoke<bool>(
          composeSmsMethod,
          <String, String>{'number': wanted, 'text': text},
        ) ??
        false;
  }

  /// Sets the timer or alarm [request] describes in the phone's clock app.
  ///
  /// True when the clock app took it. A request of any other kind, or a
  /// platform with no clock channel, answers false rather than throwing.
  Future<bool> runClock(DeviceActionRequest request) async {
    if (!_supported) {
      return false;
    }
    final String label = request.label ?? '';
    switch (request.kind) {
      case DeviceActionKind.setTimer:
        final int? seconds = request.seconds;
        if (seconds == null) {
          return false;
        }
        return await _invoke<bool>(setTimerMethod, <String, String>{
              'seconds': '$seconds',
              'label': label,
            }) ??
            false;
      case DeviceActionKind.setAlarm:
        final int? hour = request.hour;
        final int? minute = request.minute;
        if (hour == null || minute == null) {
          return false;
        }
        return await _invoke<bool>(setAlarmMethod, <String, String>{
              'hour': '$hour',
              'minute': '$minute',
              'label': label,
            }) ??
            false;
      case DeviceActionKind.openApp:
      case DeviceActionKind.call:
      case DeviceActionKind.sendMessage:
      case DeviceActionKind.createEvent:
      case DeviceActionKind.createReminder:
      case DeviceActionKind.startInterpreter:
        return false;
    }
  }

  /// Opens the phone's calendar with the entry [request] describes filled in.
  ///
  /// Pulse writes nothing itself: the calendar app opens on a new entry and
  /// the person's own tap on Save is what creates it, so no calendar
  /// permission exists in this app. The start and end go over as milliseconds
  /// since the epoch, worked out here on the phone's own time zone. True when
  /// the calendar app opened.
  Future<bool> createEvent(DeviceActionRequest request) async {
    final DateTime? start = request.start;
    final String title = request.title?.trim() ?? '';
    if (!_supported ||
        request.kind != DeviceActionKind.createEvent ||
        start == null ||
        title.isEmpty) {
      return false;
    }
    final int minutes =
        request.durationMinutes ?? DeviceActionRequest.defaultEventMinutes;
    final DateTime end = start.add(Duration(minutes: minutes));
    return await _invoke<bool>(createEventMethod, <String, String>{
          'title': title,
          'begin': '${start.millisecondsSinceEpoch}',
          'end': '${end.millisecondsSinceEpoch}',
          'place': request.place ?? '',
        }) ??
        false;
  }

  /// Phone numbers in the contact book for a spoken [name].
  Future<ContactLookup> lookupContact(String name) async {
    final String wanted = name.trim();
    if (!_supported || wanted.isEmpty) {
      return const ContactLookup(ContactLookupStatus.unavailable);
    }
    final Map<Object?, Object?>? reply = await _invoke<Map<Object?, Object?>>(
      lookupContactMethod,
      <String, String>{'name': wanted},
    );
    if (reply == null) {
      return const ContactLookup(ContactLookupStatus.unavailable);
    }
    if (reply['status'] == 'permission_required') {
      return const ContactLookup(ContactLookupStatus.permissionRequired);
    }
    final Object? raw = reply['matches'];
    final List<ContactMatch> matches = <ContactMatch>[
      if (raw is List<Object?>)
        for (final Object? item in raw)
          if (item is Map<Object?, Object?> &&
              item['name'] is String &&
              item['number'] is String)
            ContactMatch(
              name: item['name']! as String,
              number: item['number']! as String,
            ),
    ];
    return matches.isEmpty
        ? const ContactLookup(ContactLookupStatus.none)
        : ContactLookup(ContactLookupStatus.found, matches);
  }

  Future<T?> _invoke<T>(String method, Map<String, String> arguments) async {
    try {
      return await _channel.invokeMethod<T>(method, arguments);
    } on MissingPluginException {
      return null;
    } on PlatformException {
      return null;
    }
  }
}

final Provider<DeviceActions> deviceActionsProvider =
    Provider<DeviceActions>((Ref ref) => DeviceActions());
