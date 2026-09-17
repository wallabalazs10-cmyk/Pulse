import '../errors/app_exception.dart';
import 'app_environment.dart';

/// Client configuration, resolved at build time.
///
/// Values are injected with `--dart-define` and never committed. The client
/// holds no provider API keys and no database credentials (Repository Blueprint
/// §4); it talks only to the Pulse API.
///
/// Everything here is client-safe by definition: whatever is compiled into the
/// app is readable by anyone who has the app. Server-only configuration lives
/// exclusively in the backend process.
class AppConfig {
  const AppConfig({
    required this.environment,
    required this.apiBaseUrl,
    this.supabaseUrl = '',
    this.supabaseAnonKey = '',
  });

  /// Resolves configuration from compile-time defines.
  ///
  /// Build with:
  ///
  ///     flutter run --dart-define-from-file=config/development.json
  factory AppConfig.fromEnvironment() {
    return AppConfig.resolve(
      environment: const String.fromEnvironment(
        'PULSE_ENV',
        defaultValue: 'development',
      ),
      supabaseUrl: const String.fromEnvironment('SUPABASE_URL'),
      supabaseAnonKey: const String.fromEnvironment('SUPABASE_ANON_KEY'),
      apiBaseUrl: const String.fromEnvironment(
        'PULSE_API_BASE_URL',
        defaultValue: 'http://10.0.2.2:8000',
      ),
    );
  }

  /// Validates and builds configuration from raw string values.
  ///
  /// Separated from [AppConfig.fromEnvironment] so the rules are testable:
  /// `String.fromEnvironment` is compile-time constant and cannot be varied
  /// from a test.
  ///
  /// Throws [ConfigurationException] when a value is missing or would point the
  /// build at the wrong environment.
  ///
  /// [supabaseUrl] and [supabaseAnonKey] are optional and carry no rules of
  /// their own: a build that supplies neither is a build that cannot sign in,
  /// which [canAuthenticate] reports and the composition root acts on. They are
  /// passed through rather than validated here so this factory keeps a single
  /// responsibility -- the API endpoint rules.
  factory AppConfig.resolve({
    required String environment,
    required String apiBaseUrl,
    String supabaseUrl = '',
    String supabaseAnonKey = '',
  }) {
    final AppEnvironment? resolved = AppEnvironment.tryParse(environment);
    if (resolved == null) {
      throw const ConfigurationException(
        'Unknown environment. Expected development, staging or production.',
        variables: <String>['PULSE_ENV'],
      );
    }

    final String trimmedUrl = apiBaseUrl.trim();
    if (trimmedUrl.isEmpty) {
      throw const ConfigurationException(
        'API base URL is not configured.',
        variables: <String>['PULSE_API_BASE_URL'],
      );
    }

    final Uri? uri = Uri.tryParse(trimmedUrl);
    if (uri == null || !uri.hasScheme || uri.host.isEmpty) {
      throw const ConfigurationException(
        'API base URL is not a valid absolute URL.',
        variables: <String>['PULSE_API_BASE_URL'],
      );
    }

    if (resolved.requiresHttps && uri.scheme != 'https') {
      throw ConfigurationException(
        'The ${resolved.name} build must use an https API endpoint.',
        variables: const <String>['PULSE_API_BASE_URL'],
      );
    }

    // A development build talking to a remote host is almost always a mistaken
    // configuration rather than a deliberate choice. Point PULSE_ENV at the
    // environment you actually mean instead.
    if (resolved.isDevelopment && !_isLocalHost(uri.host)) {
      throw const ConfigurationException(
        'A development build may only target a local API. Set PULSE_ENV to '
        'staging or production to target a deployed environment.',
        variables: <String>['PULSE_ENV', 'PULSE_API_BASE_URL'],
      );
    }

    return AppConfig(
      environment: resolved,
      apiBaseUrl: _stripTrailingSlash(trimmedUrl),
      supabaseUrl: supabaseUrl.trim(),
      supabaseAnonKey: supabaseAnonKey.trim(),
    );
  }

  final AppEnvironment environment;
  final String apiBaseUrl;

  /// Supabase project URL, supplied at build time.
  final String supabaseUrl;

  /// Supabase **anon** key. Client-safe by design: it grants nothing on its
  /// own, and every Pulse route re-verifies the resulting user token
  /// server-side. The service-role key must never reach the client.
  final String supabaseAnonKey;

  /// Whether sign-in can work in this build.
  bool get canAuthenticate =>
      supabaseUrl.isNotEmpty && supabaseAnonKey.isNotEmpty;

  static bool _isLocalHost(String host) {
    const Set<String> loopback = <String>{
      'localhost',
      '127.0.0.1',
      '::1',
      // Android emulator alias for the host machine.
      '10.0.2.2',
      // Genymotion alias for the host machine.
      '10.0.3.2',
    };
    if (loopback.contains(host)) {
      return true;
    }
    // Private LAN ranges, for testing on a physical device.
    return host.startsWith('192.168.') ||
        host.startsWith('10.') ||
        RegExp(r'^172\.(1[6-9]|2\d|3[01])\.').hasMatch(host);
  }

  static String _stripTrailingSlash(String url) {
    return url.endsWith('/') ? url.substring(0, url.length - 1) : url;
  }
}
