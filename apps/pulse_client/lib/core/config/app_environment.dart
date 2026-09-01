/// Which environment the client was built for.
///
/// Supplied at build time via `--dart-define=PULSE_ENV=...`, normally through
/// `--dart-define-from-file=config/<environment>.json`.
enum AppEnvironment {
  development,
  staging,
  production;

  /// Parses an environment name, returning `null` when unrecognised.
  ///
  /// Returns null rather than throwing so the caller can raise a
  /// configuration error that names the offending variable.
  static AppEnvironment? tryParse(String value) {
    for (final AppEnvironment environment in AppEnvironment.values) {
      if (environment.name == value.trim().toLowerCase()) {
        return environment;
      }
    }
    return null;
  }

  bool get isDevelopment => this == AppEnvironment.development;

  bool get isProduction => this == AppEnvironment.production;

  /// Whether this environment must use a transport-secured API endpoint.
  bool get requiresHttps => this != AppEnvironment.development;
}
