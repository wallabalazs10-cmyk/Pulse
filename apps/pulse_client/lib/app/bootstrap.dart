import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

import '../core/config/app_config.dart';
import '../core/errors/app_exception.dart';
import 'app.dart';

/// Composition root.
///
/// Later tasks add logging, error reporting and storage initialisation here so
/// that `main()` stays a single call and startup order is explicit.
Future<void> bootstrap() async {
  WidgetsFlutterBinding.ensureInitialized();

  // Supabase must be initialised before the first provider reads it, which is
  // why this is here rather than lazily inside the token provider.
  final AppConfig config = AppConfig.fromEnvironment();

  // A build without Supabase configuration cannot function: AuthGate holds
  // every screen behind a session, and every Pulse API route needs a bearer
  // token. Refusing here names the missing variables. The alternative is an
  // assertion from `Supabase.instance` on the first frame, once AuthGate reads
  // the auth controller -- which names nothing and looks like a crash.
  if (!config.canAuthenticate) {
    throw const ConfigurationException(
      'Supabase configuration is missing, so sign-in cannot work. Supply it '
      'with --dart-define-from-file, as config/staging.json.example shows.',
      variables: <String>['SUPABASE_URL', 'SUPABASE_ANON_KEY'],
    );
  }

  await Supabase.initialize(
    url: config.supabaseUrl,
    publishableKey: config.supabaseAnonKey,
  );

  runApp(
    const ProviderScope(
      child: PulseApp(),
    ),
  );
}
