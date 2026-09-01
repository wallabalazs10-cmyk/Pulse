import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/errors/app_exception.dart';

void main() {
  group('AppEnvironment', () {
    test('parses the three canonical environments', () {
      expect(
        AppEnvironment.tryParse('development'),
        AppEnvironment.development,
      );
      expect(AppEnvironment.tryParse('staging'), AppEnvironment.staging);
      expect(AppEnvironment.tryParse('production'), AppEnvironment.production);
    });

    test('is tolerant of surrounding whitespace and case', () {
      expect(
        AppEnvironment.tryParse('  Production '),
        AppEnvironment.production,
      );
    });

    test('returns null for an unknown name', () {
      expect(AppEnvironment.tryParse('prod'), isNull);
      expect(AppEnvironment.tryParse(''), isNull);
    });

    test('only development may use plain http', () {
      expect(AppEnvironment.development.requiresHttps, isFalse);
      expect(AppEnvironment.staging.requiresHttps, isTrue);
      expect(AppEnvironment.production.requiresHttps, isTrue);
    });
  });

  group('AppConfig.resolve', () {
    test('accepts a local development configuration', () {
      final AppConfig config = AppConfig.resolve(
        environment: 'development',
        apiBaseUrl: 'http://10.0.2.2:8000',
      );

      expect(config.environment, AppEnvironment.development);
      expect(config.apiBaseUrl, 'http://10.0.2.2:8000');
    });

    test('accepts a LAN address for physical-device testing', () {
      final AppConfig config = AppConfig.resolve(
        environment: 'development',
        apiBaseUrl: 'http://192.168.1.20:8000',
      );

      expect(config.environment, AppEnvironment.development);
    });

    test('strips a trailing slash so paths concatenate predictably', () {
      final AppConfig config = AppConfig.resolve(
        environment: 'development',
        apiBaseUrl: 'http://localhost:8000/',
      );

      expect(config.apiBaseUrl, 'http://localhost:8000');
    });

    test('rejects an unknown environment and names the variable', () {
      expect(
        () => AppConfig.resolve(
          environment: 'prod',
          apiBaseUrl: 'https://api.example.com',
        ),
        throwsA(
          isA<ConfigurationException>().having(
            (ConfigurationException e) => e.variables,
            'variables',
            contains('PULSE_ENV'),
          ),
        ),
      );
    });

    test('rejects a missing API base URL', () {
      expect(
        () => AppConfig.resolve(environment: 'development', apiBaseUrl: '  '),
        throwsA(
          isA<ConfigurationException>().having(
            (ConfigurationException e) => e.variables,
            'variables',
            contains('PULSE_API_BASE_URL'),
          ),
        ),
      );
    });

    test('rejects a malformed API base URL', () {
      expect(
        () => AppConfig.resolve(
          environment: 'development',
          apiBaseUrl: 'not-a-url',
        ),
        throwsA(isA<ConfigurationException>()),
      );
    });

    test('rejects a development build pointing at a remote host', () {
      expect(
        () => AppConfig.resolve(
          environment: 'development',
          apiBaseUrl: 'https://api.pulse.example.com',
        ),
        throwsA(
          isA<ConfigurationException>().having(
            (ConfigurationException e) => e.variables,
            'variables',
            contains('PULSE_ENV'),
          ),
        ),
      );
    });

    test('rejects staging over plain http', () {
      expect(
        () => AppConfig.resolve(
          environment: 'staging',
          apiBaseUrl: 'http://staging.example.com',
        ),
        throwsA(isA<ConfigurationException>()),
      );
    });

    test('rejects production over plain http', () {
      expect(
        () => AppConfig.resolve(
          environment: 'production',
          apiBaseUrl: 'http://api.example.com',
        ),
        throwsA(isA<ConfigurationException>()),
      );
    });

    test('accepts staging and production over https', () {
      expect(
        AppConfig.resolve(
          environment: 'staging',
          apiBaseUrl: 'https://staging-api.example.com',
        ).environment,
        AppEnvironment.staging,
      );
      expect(
        AppConfig.resolve(
          environment: 'production',
          apiBaseUrl: 'https://api.example.com',
        ).environment,
        AppEnvironment.production,
      );
    });

    test('configuration errors never echo the configured value', () {
      try {
        AppConfig.resolve(
          environment: 'development',
          apiBaseUrl: 'https://secret-internal-host.example.com',
        );
        fail('expected a ConfigurationException');
      } on ConfigurationException catch (error) {
        expect(error.toString(), isNot(contains('secret-internal-host')));
      }
    });
  });
}
