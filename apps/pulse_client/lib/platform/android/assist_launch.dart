import 'dart:async';
import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

/// The assistant entry on Android (M12.1).
///
/// When Pulse is the device's default digital assistant, a long press on Home
/// opens the app through the native `PulseVoiceInteractionSession` (see
/// `scripts/android/`). The native `MainActivity` reports that over the
/// `pulse/assist` method channel; this class is the Dart end of it.
///
/// Two signals, deliberately separate:
///
/// * [consume] -- asked once at start-up. `true` exactly once when the app
///   was launched by the assistant, so a later restart never replays it.
/// * [requests] -- fires when the assistant is invoked while the app is
///   already running.
///
/// Anywhere the channel does not exist -- Windows, tests, an Android build
/// bootstrapped without the templates -- both answer "no", never throw: the
/// assistant entry is an addition, and its absence must cost nothing.
class AssistLaunch {
  AssistLaunch({MethodChannel? channel, bool? supported})
      : _channel = channel ?? const MethodChannel(channelName),
        _supported = supported ?? (!kIsWeb && Platform.isAndroid) {
    if (_supported) {
      _channel.setMethodCallHandler(_onPlatformCall);
    }
  }

  static const String channelName = 'pulse/assist';
  static const String consumeMethod = 'consumeLaunchReason';
  static const String requestedMethod = 'assistRequested';
  static const String assistReason = 'assist';

  final MethodChannel _channel;
  final bool _supported;
  final StreamController<void> _requests = StreamController<void>.broadcast();

  /// Whether this launch came from the assistant. Answers once.
  Future<bool> consume() async {
    if (!_supported) {
      return false;
    }
    try {
      final String? reason =
          await _channel.invokeMethod<String>(consumeMethod);
      return reason == assistReason;
    } on MissingPluginException {
      return false;
    } on PlatformException {
      return false;
    }
  }

  /// Assistant invocations that arrive while the app is running.
  Stream<void> get requests => _requests.stream;

  Future<Object?> _onPlatformCall(MethodCall call) async {
    if (call.method == requestedMethod) {
      _requests.add(null);
      return null;
    }
    throw MissingPluginException('${call.method} is not handled');
  }

  void dispose() {
    if (_supported) {
      _channel.setMethodCallHandler(null);
    }
    unawaited(_requests.close());
  }
}

final Provider<AssistLaunch> assistLaunchProvider = Provider<AssistLaunch>(
  (Ref ref) {
    final AssistLaunch launch = AssistLaunch();
    ref.onDispose(launch.dispose);
    return launch;
  },
);
