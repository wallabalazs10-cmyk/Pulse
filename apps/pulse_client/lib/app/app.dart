import 'package:flutter/material.dart';

import '../ui/theme/app_theme.dart';
import '../features/auth/sign_in_screen.dart';
import 'router.dart';

/// Root application widget.
class PulseApp extends StatelessWidget {
  const PulseApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Pulse',
      debugShowCheckedModeBanner: false,
      theme: AppTheme.dark,
      initialRoute: AppRoutes.home,
      routes: AppRoutes.routes(),
      // No screen is reachable without a session. The server rejects
      // unauthenticated calls anyway; this means the user meets a login box
      // rather than a wall of errors.
      builder: (BuildContext context, Widget? child) =>
          AuthGate(child: child ?? const SizedBox.shrink()),
    );
  }
}
