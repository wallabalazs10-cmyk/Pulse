import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/platform/android/assist_launch.dart';

/// The Dart end of the `pulse/assist` channel (M12.1): consume once, hear
/// running-app requests, and cost nothing where the channel does not exist.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const MethodChannel channel = MethodChannel(AssistLaunch.channelName);
  final TestDefaultBinaryMessenger messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  test('consume is true when the platform reports an assistant launch',
      () async {
    final List<String> calls = <String>[];
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
      calls.add(call.method);
      return AssistLaunch.assistReason;
    });
    final AssistLaunch launch = AssistLaunch(channel: channel, supported: true);

    expect(await launch.consume(), isTrue);
    expect(calls, <String>[AssistLaunch.consumeMethod]);
    launch.dispose();
  });

  test('consume is false for an ordinary launch', () async {
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async => null);
    final AssistLaunch launch = AssistLaunch(channel: channel, supported: true);

    expect(await launch.consume(), isFalse);
    launch.dispose();
  });

  test('a missing native side answers false instead of throwing', () async {
    // No handler registered: invokeMethod raises MissingPluginException.
    final AssistLaunch launch = AssistLaunch(channel: channel, supported: true);

    expect(await launch.consume(), isFalse);
    launch.dispose();
  });

  test('an unsupported platform never touches the channel', () async {
    final List<String> calls = <String>[];
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async {
      calls.add(call.method);
      return AssistLaunch.assistReason;
    });
    final AssistLaunch launch =
        AssistLaunch(channel: channel, supported: false);

    expect(await launch.consume(), isFalse);
    expect(calls, isEmpty);
    launch.dispose();
  });

  test('assistRequested from the platform reaches the requests stream',
      () async {
    final AssistLaunch launch = AssistLaunch(channel: channel, supported: true);
    final Completer<void> seen = Completer<void>();
    final StreamSubscription<void> sub =
        launch.requests.listen((_) => seen.complete());

    await messenger.handlePlatformMessage(
      AssistLaunch.channelName,
      channel.codec.encodeMethodCall(
        const MethodCall(AssistLaunch.requestedMethod),
      ),
      (ByteData? _) {},
    );

    await seen.future.timeout(const Duration(seconds: 1));
    await sub.cancel();
    launch.dispose();
  });
}
