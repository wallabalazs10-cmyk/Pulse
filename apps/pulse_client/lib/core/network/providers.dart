import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'package:supabase_flutter/supabase_flutter.dart';

import '../auth/auth_token_provider.dart';
import '../auth/supabase_auth_token_provider.dart';
import '../config/app_config.dart';
import 'car_mode.dart';
import 'health_status.dart';
import 'pulse_api_client.dart';

/// Client configuration, resolved from `--dart-define` values.
final Provider<AppConfig> appConfigProvider = Provider<AppConfig>(
  (Ref ref) => AppConfig.fromEnvironment(),
);

/// The bearer token supplied on outbound requests.
///
/// Backed by Supabase. Overridden in tests.
///
/// Falls back to the no-op provider only when the build carries no Supabase
/// configuration, so a misconfigured build fails with the server's 401 rather
/// than crashing at startup. `AppConfig.canAuthenticate` is what distinguishes
/// the two, and the release checklist gates on this wiring being real.
final Provider<AuthTokenProvider> authTokenProvider = Provider<AuthTokenProvider>(
  (Ref ref) {
    if (!ref.watch(appConfigProvider).canAuthenticate) {
      return const NoAuthTokenProvider();
    }
    return SupabaseAuthTokenProvider(Supabase.instance.client);
  },
);

/// Shared API client instance.
final Provider<PulseApiClient> pulseApiClientProvider =
    Provider<PulseApiClient>(
  (Ref ref) {
    final PulseApiClient client =
        PulseApiClient(
      config: ref.watch(appConfigProvider),
      tokens: ref.watch(authTokenProvider),
      carMode: () => ref.read(carModeProvider),
    );
    ref.onDispose(client.dispose);
    return client;
  },
);

/// Backend health.
///
/// Business logic lives here rather than in a widget, which is the layering
/// rule the client must hold to from the first screen onward.
final FutureProvider<HealthStatus> healthProvider =
    FutureProvider<HealthStatus>(
  (Ref ref) => ref.watch(pulseApiClientProvider).fetchHealth(),
);
