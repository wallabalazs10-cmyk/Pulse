import 'dart:convert';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/providers.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/memory/memory_controller.dart';
import 'package:pulse_client/features/permissions/permission_controller.dart';
import 'package:pulse_client/features/permissions/permission_models.dart';

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

Map<String, Object?> _permission({
  String capability = 'LONG_TERM_MEMORY',
  String state = 'ALWAYS',
  bool available = true,
}) =>
    <String, Object?>{
      'capability': capability,
      'scope': 'GLOBAL',
      'state': state,
      'granted_at': state == 'DENIED' ? null : '2026-08-01T10:00:00Z',
      'updated_at': '2026-08-01T10:00:00Z',
      'purpose': 'Remember things across conversations.',
      'available': available,
    };

ProviderContainer _container(PulseApiClient client) => ProviderContainer(
      overrides: <Override>[
        pulseApiClientProvider.overrideWithValue(client),
      ],
    );

void main() {
  test('loading lists every capability, including unavailable ones', () async {
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient(
        (http.Request request) async => http.Response(
          jsonEncode(<Object?>[
            _permission(),
            _permission(capability: 'CAMERA', state: 'DENIED', available: false),
          ]),
          200,
        ),
      ),
    );
    final ProviderContainer container = _container(client);
    addTearDown(container.dispose);

    await container
        .read(permissionCenterControllerProvider.notifier)
        .load();
    final PermissionCenterState state =
        container.read(permissionCenterControllerProvider);

    expect(state.phase, PermissionPhase.ready);
    expect(state.items, hasLength(2));
    // Shown, not hidden.
    expect(
      state.items.firstWhere((PermissionItem i) => i.capability == 'CAMERA')
          .available,
      isFalse,
    );
  });

  test('an unavailable capability is never active even if granted', () {
    final PermissionItem item = PermissionItem.fromJson(
      Map<String, dynamic>.from(
        _permission(capability: 'CAMERA', state: 'ALWAYS', available: false),
      ),
    );

    // Mirrors the server rule: a stored grant on a capability with no
    // implementation must not read as switched on.
    expect(item.isActive, isFalse);
    expect(item.stateLabel, 'Not available yet');
  });

  test('a paused capability is not active', () {
    final PermissionItem item = PermissionItem.fromJson(
      Map<String, dynamic>.from(_permission(state: 'PAUSED')),
    );

    expect(item.isActive, isFalse);
    expect(item.stateLabel, 'Paused');
  });

  test('revoking memory reloads the Memory Center', () async {
    // The acceptance criterion: revoking must immediately block the capability,
    // and a stale Memory Center would look as though it had not.
    int memoryListCalls = 0;
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient((http.Request request) async {
        if (request.url.path.startsWith('/v1/memories')) {
          memoryListCalls += 1;
          return http.Response(
            jsonEncode(<String, Object?>{
              'detail': <String, Object?>{
                'error': 'PERMISSION_REQUIRED',
                'capability': 'LONG_TERM_MEMORY',
                'reason': 'DENIED',
              },
            }),
            403,
          );
        }
        if (request.method == 'PATCH') {
          return http.Response(jsonEncode(_permission(state: 'DENIED')), 200);
        }
        return http.Response(jsonEncode(<Object?>[_permission()]), 200);
      }),
    );
    final ProviderContainer container = _container(client);
    addTearDown(container.dispose);

    await container.read(permissionCenterControllerProvider.notifier).load();
    await container
        .read(permissionCenterControllerProvider.notifier)
        .revoke('LONG_TERM_MEMORY');

    expect(memoryListCalls, greaterThan(0));
    // And the Memory Center reflects it rather than showing stale rows.
    expect(
      container.read(memoryCenterControllerProvider).phase,
      MemoryPhase.disabled,
    );
  });

  test('granting an unavailable capability explains rather than errors',
      () async {
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient((http.Request request) async {
        if (request.method == 'PATCH') {
          return http.Response(
            jsonEncode(<String, Object?>{'detail': 'not available'}),
            409,
          );
        }
        return http.Response(
          jsonEncode(<Object?>[
            _permission(capability: 'CAMERA', state: 'DENIED', available: false),
          ]),
          200,
        );
      }),
    );
    final ProviderContainer container = _container(client);
    addTearDown(container.dispose);

    await container.read(permissionCenterControllerProvider.notifier).load();
    await container
        .read(permissionCenterControllerProvider.notifier)
        .set('CAMERA', PermissionState.always);

    final PermissionCenterState state =
        container.read(permissionCenterControllerProvider);
    // Information, not a fault, and not a raw status code.
    expect(state.notice, isNotNull);
    expect(state.errorMessage, isNull);
    expect(state.notice, isNot(contains('409')));
  });

  test('resume tells the user permissions came back for this session only',
      () async {
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient((http.Request request) async {
        if (request.url.path.endsWith('/resume')) {
          return http.Response(jsonEncode(<String, Object?>{'affected': 2}), 200);
        }
        if (request.url.path.startsWith('/v1/memories')) {
          return http.Response(jsonEncode(<Object?>[]), 200);
        }
        return http.Response(
          jsonEncode(<Object?>[_permission(state: 'SESSION')]),
          200,
        );
      }),
    );
    final ProviderContainer container = _container(client);
    addTearDown(container.dispose);

    await container.read(permissionCenterControllerProvider.notifier).resumeAll();

    final String notice =
        container.read(permissionCenterControllerProvider).notice!;
    // The server cannot restore the previous state; the user is told why
    // rather than left to assume a bug.
    expect(notice, contains('this session'));
  });

  test('emergency controls are offered only when they would do something', () {
    const PermissionCenterState empty = PermissionCenterState(
      items: <PermissionItem>[],
      phase: PermissionPhase.ready,
    );

    expect(empty.hasActivePermissions, isFalse);
    expect(empty.hasPausedPermissions, isFalse);
  });
}
