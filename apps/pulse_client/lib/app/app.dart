import 'package:flutter/material.dart';

import '../features/auth/sign_in_screen.dart';
import '../features/voice/voice_screen.dart';
import '../platform/android/assist_entry.dart';
import '../ui/theme/app_theme.dart';
import 'router.dart';

/// Root application widget.
class PulseApp extends StatelessWidget {
  const PulseApp({super.key});

  /// Lets the assistant entry (M12.1) navigate from outside the route tree.
  /// One app, one navigator, so a single key.
  static final GlobalKey<NavigatorState> navigatorKey =
      GlobalKey<NavigatorState>();

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Pulse',
      debugShowCheckedModeBanner: false,
      theme: AppTheme.dark,
      navigatorKey: navigatorKey,
      initialRoute: AppRoutes.home,
      routes: AppRoutes.routes(),
      // No screen is reachable without a session. The server rejects
      // unauthenticated calls anyway; this means the user meets a login box
      // rather than a wall of errors. The assistant entry sits under the gate
      // for the same reason: a long press on Home never skips sign-in.
      builder: (BuildContext context, Widget? child) => AuthGate(
        child: AssistEntry(
          navigatorKey: navigatorKey,
          route: AppRoutes.voice,
          arguments: VoiceScreen.assistArgument,
          child: child ?? const SizedBox.shrink(),
        ),
      ),
    );
  }
}
