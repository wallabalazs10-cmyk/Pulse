import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/platform/android/assist_entry.dart';
import 'package:pulse_client/platform/android/assist_launch.dart';

/// An assistant launch lands on the voice route, once; an ordinary launch
/// stays home; a request while running opens it too (M12.1).
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const MethodChannel channel = MethodChannel(AssistLaunch.channelName);
  final TestDefaultBinaryMessenger messenger =
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;

  tearDown(() => messenger.setMockMethodCallHandler(channel, null));

  Widget app(AssistLaunch launch, GlobalKey<NavigatorState> key) {
    return ProviderScope(
      overrides: <Override>[assistLaunchProvider.overrideWithValue(launch)],
      child: MaterialApp(
        navigatorKey: key,
        initialRoute: '/',
        routes: <String, WidgetBuilder>{
          '/': (BuildContext context) => const Text('home'),
          '/voice': (BuildContext context) => Text(
                'voice ${ModalRoute.of(context)?.settings.arguments}',
              ),
        },
        builder: (BuildContext context, Widget? child) => AssistEntry(
          navigatorKey: key,
          route: '/voice',
          arguments: 'assist',
          child: child ?? const SizedBox.shrink(),
        ),
      ),
    );
  }

  testWidgets('an assistant launch opens the voice route with the argument',
      (WidgetTester tester) async {
    messenger.setMockMethodCallHandler(
      channel,
      (MethodCall call) async => AssistLaunch.assistReason,
    );
    final GlobalKey<NavigatorState> key = GlobalKey<NavigatorState>();
    final AssistLaunch launch = AssistLaunch(channel: channel, supported: true);

    await tester.pumpWidget(app(launch, key));
    await tester.pumpAndSettle();

    expect(find.text('voice assist'), findsOneWidget);
    expect(find.text('home'), findsNothing);
    launch.dispose();
  });

  testWidgets('an ordinary launch stays on the home route',
      (WidgetTester tester) async {
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async => null);
    final GlobalKey<NavigatorState> key = GlobalKey<NavigatorState>();
    final AssistLaunch launch = AssistLaunch(channel: channel, supported: true);

    await tester.pumpWidget(app(launch, key));
    await tester.pumpAndSettle();

    expect(find.text('home'), findsOneWidget);
    launch.dispose();
  });

  testWidgets('a request while running opens the voice route, only once',
      (WidgetTester tester) async {
    messenger.setMockMethodCallHandler(channel, (MethodCall call) async => null);
    final GlobalKey<NavigatorState> key = GlobalKey<NavigatorState>();
    final AssistLaunch launch = AssistLaunch(channel: channel, supported: true);

    await tester.pumpWidget(app(launch, key));
    await tester.pumpAndSettle();
    expect(find.text('home'), findsOneWidget);

    Future<void> request() => messenger.handlePlatformMessage(
          AssistLaunch.channelName,
          channel.codec.encodeMethodCall(
            const MethodCall(AssistLaunch.requestedMethod),
          ),
          (ByteData? _) {},
        );

    await request();
    await request();
    await tester.pumpAndSettle();

    expect(find.text('voice assist'), findsOneWidget);
    // Popping once must land on home: the second request pushed nothing.
    key.currentState!.pop();
    await tester.pumpAndSettle();
    expect(find.text('home'), findsOneWidget);
    expect(find.text('voice assist'), findsNothing);
    launch.dispose();
  });
}
