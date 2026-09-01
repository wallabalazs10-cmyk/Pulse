import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

import '../core/config/app_config.dart';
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
  if (config.canAuthenticate) {
    await Supabase.initialize(
      url: config.supabaseUrl,
      anonKey: config.supabaseAnonKey,
    );
  }

  runApp(
    const ProviderScope(
      child: PulseApp(),
    ),
  );
}
