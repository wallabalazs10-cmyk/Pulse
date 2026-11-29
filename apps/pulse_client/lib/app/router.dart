import 'package:flutter/material.dart';

import '../features/conversation/conversation_screen.dart';
import '../features/documents/documents_screen.dart';
import '../features/home_orb/health_check_screen.dart';
import '../features/interpreter/interpreter_launch.dart';
import '../features/interpreter/interpreter_screen.dart';
import '../features/memory/memory_center_screen.dart';
import '../features/permissions/permission_center_screen.dart';
import '../features/settings/settings_screen.dart';
import '../features/voice/voice_screen.dart';

/// Route table.
///
/// TASK 20 added the conversation screen, TASK 21 the Memory Center and
/// TASK 22 the Permission Center. M5.5 added the voice screen, which is
/// reachable on its own route rather than replacing the conversation screen:
/// the two paths share the Brain, not the surface.
abstract final class AppRoutes {
  static const String home = '/';
  static const String health = '/health';
  static const String memories = '/memories';
  static const String permissions = '/permissions';
  static const String voice = '/voice';
  static const String interpreter = '/interpreter';
  static const String documents = '/documents';
  static const String settings = '/settings';

  static Map<String, WidgetBuilder> routes() => <String, WidgetBuilder>{
        home: (BuildContext context) => const ConversationScreen(),
        // Kept as a diagnostic route rather than the landing screen: useful
        // when connectivity is in question, not something a user should meet.
        health: (BuildContext context) => const HealthCheckScreen(),
        memories: (BuildContext context) => const MemoryCenterScreen(),
        permissions: (BuildContext context) => const PermissionCenterScreen(),
        interpreter: (BuildContext context) {
          // Opened by "start the interpreter" with the languages the person
          // named (M13.3), or by the button on the voice screen with none.
          final Object? arguments = ModalRoute.of(context)?.settings.arguments;
          return InterpreterScreen(
            launch: arguments is InterpreterLaunch ? arguments : null,
          );
        },
        documents: (BuildContext context) => const DocumentsScreen(),
        settings: (BuildContext context) => const SettingsScreen(),
        voice: (BuildContext context) => VoiceScreen(
              autoStart: ModalRoute.of(context)?.settings.arguments ==
                  VoiceScreen.assistArgument,
            ),
      };
}
