import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/network/health_status.dart';
import '../../core/network/providers.dart';

/// Task 01 shell screen.
///
/// Its only job is to prove the client can reach the Pulse API. It is replaced
/// by the Orb home screen in TASK 20; nothing product-facing should be added
/// here in the meantime.
class HealthCheckScreen extends ConsumerWidget {
  const HealthCheckScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final AsyncValue<HealthStatus> health = ref.watch(healthProvider);

    return Scaffold(
      appBar: AppBar(title: const Text('Pulse')),
      body: Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: health.when(
            loading: () => const CircularProgressIndicator(),
            error: (Object error, StackTrace _) => _StatusMessage(
              key: const Key('health-error'),
              icon: Icons.cloud_off,
              title: 'Backend unreachable',
              detail: error is Exception ? '$error' : 'Unknown error',
              onRetry: () => ref.invalidate(healthProvider),
            ),
            data: (HealthStatus status) => _StatusMessage(
              key: const Key('health-ok'),
              icon: Icons.check_circle_outline,
              title: 'Connected to ${status.service}',
              detail: 'version ${status.version} · ${status.environment}',
              onRetry: () => ref.invalidate(healthProvider),
            ),
          ),
        ),
      ),
    );
  }
}

class _StatusMessage extends StatelessWidget {
  const _StatusMessage({
    required this.icon,
    required this.title,
    required this.detail,
    required this.onRetry,
    super.key,
  });

  final IconData icon;
  final String title;
  final String detail;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    final ThemeData theme = Theme.of(context);

    return Column(
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        Icon(icon, size: 48, color: theme.colorScheme.primary),
        const SizedBox(height: 16),
        Text(
          title,
          style: theme.textTheme.titleMedium,
          textAlign: TextAlign.center,
        ),
        const SizedBox(height: 8),
        Text(
          detail,
          style: theme.textTheme.bodySmall,
          textAlign: TextAlign.center,
        ),
        const SizedBox(height: 24),
        FilledButton(onPressed: onRetry, child: const Text('Retry')),
      ],
    );
  }
}
