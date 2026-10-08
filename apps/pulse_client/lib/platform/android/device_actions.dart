import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

/// Things only the phone can do, asked for by the Brain (M12.2).
///
/// The server emits a `device_action` event instead of running a tool: it
/// cannot open an app, and it does not pretend to. This is the Dart end of
/// the `pulse/device` method channel the native `MainActivity` serves.
///
/// Where the channel does not exist -- Windows, tests, a build bootstrapped
/// without the templates -- every action answers "could not", never throws.
class DeviceActions {
  DeviceActions({MethodChannel? channel, bool? supported})
      : _channel = channel ?? const MethodChannel(channelName),
        _supported = supported ?? (!kIsWeb && Platform.isAndroid);

  static const String channelName = 'pulse/device';
  static const String openAppMethod = 'openApp';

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
    try {
      return await _channel.invokeMethod<String>(
        openAppMethod,
        <String, String>{'name': wanted},
      );
    } on MissingPluginException {
      return null;
    } on PlatformException {
      return null;
    }
  }
}

final Provider<DeviceActions> deviceActionsProvider =
    Provider<DeviceActions>((Ref ref) => DeviceActions());
