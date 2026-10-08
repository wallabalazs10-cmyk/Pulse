import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show immutable, kIsWeb;
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

/// What the Brain asked the phone to do (M12.2 / M12.3).
enum DeviceActionKind { openApp, call, sendMessage }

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
    this.requiresConfirmation = false,
  });

  final DeviceActionKind kind;
  final String? app;
  final String? contact;
  final String? number;
  final String? text;
  final bool requiresConfirmation;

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

    switch (action) {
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
