import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/core/network/health_status.dart';
import 'package:pulse_client/core/network/providers.dart';
import 'package:pulse_client/features/home_orb/health_check_screen.dart';

void main() {
  Widget wrap(List<Override> overrides) {
    return ProviderScope(
      overrides: overrides,
      child: const MaterialApp(home: HealthCheckScreen()),
    );
  }

  testWidgets('renders connected state when the API is healthy', (
    WidgetTester tester,
  ) async {
    await tester.pumpWidget(
      wrap(<Override>[
        healthProvider.overrideWith(
          (Ref ref) async => const HealthStatus(
            status: 'ok',
            service: 'pulse-api',
            version: '0.1.0',
            environment: 'development',
          ),
        ),
      ]),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('health-ok')), findsOneWidget);
    expect(find.textContaining('pulse-api'), findsOneWidget);
  });

  testWidgets('renders an error state when the API is unreachable', (
    WidgetTester tester,
  ) async {
    await tester.pumpWidget(
      wrap(<Override>[
        healthProvider.overrideWith(
          (Ref ref) async => throw Exception('offline'),
        ),
      ]),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('health-error')), findsOneWidget);
    expect(find.text('Retry'), findsOneWidget);
  });
}
