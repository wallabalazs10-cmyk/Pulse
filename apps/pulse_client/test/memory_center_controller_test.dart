import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/memory/memory_controller.dart';
import 'package:pulse_client/features/memory/memory_models.dart';

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

Map<String, Object?> _memory({String id = 'm1', String title = 'Prefers tea'}) =>
    <String, Object?>{
      'id': id,
      'category': 'PREFERENCE',
      'title': title,
      'summary': null,
      'source_type': 'EXPLICIT',
      'tags': <String>['tea'],
      'importance': 50,
      'confidence': 'HIGH',
      'confirmation_state': 'CONFIRMED',
      'expires_at': null,
      'created_at': '2026-08-01T10:00:00Z',
      'updated_at': '2026-08-01T10:00:00Z',
      'revision': 1,
      'is_indexed': false,
    };

PulseApiClient _client(
  Map<String, Object?> Function(http.Request request) handler, {
  int status = 200,
}) {
  return PulseApiClient(
    config: _config,
    httpClient: MockClient((http.Request request) async {
      if (status == 403) {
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
      return http.Response(jsonEncode(handler(request)), status);
    }),
  );
}

void main() {
  test('loading lists memories', () async {
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient(
        (http.Request request) async =>
            http.Response(jsonEncode(<Object?>[_memory()]), 200),
      ),
    );
    final MemoryCenterController controller = MemoryCenterController(client);

    await controller.load();

    expect(controller.state.phase, MemoryPhase.ready);
    expect(controller.state.items, hasLength(1));
    expect(controller.state.items.single.displayTitle, 'Prefers tea');
  });

  test('a denied capability is disabled, not empty', () async {
    // The distinction that matters: both show zero rows.
    final PulseApiClient client =
        _client((_) => <String, Object?>{}, status: 403);
    final MemoryCenterController controller = MemoryCenterController(client);

    await controller.load();

    expect(controller.state.phase, MemoryPhase.disabled);
    expect(controller.state.isGenuinelyEmpty, isFalse);
    expect(controller.state.errorMessage, isNull);
  });

  test('a transport failure is failed, not empty and not disabled', () async {
    final PulseApiClient client =
        _client((_) => <String, Object?>{}, status: 500);
    final MemoryCenterController controller = MemoryCenterController(client);

    await controller.load();

    expect(controller.state.phase, MemoryPhase.failed);
    expect(controller.state.isGenuinelyEmpty, isFalse);
  });

  test('deleting removes the item only after the server confirms', () async {
    bool deleted = false;
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient((http.Request request) async {
        if (request.method == 'DELETE') {
          deleted = true;
          return http.Response('', 204);
        }
        return http.Response(jsonEncode(<Object?>[_memory()]), 200);
      }),
    );
    final MemoryCenterController controller = MemoryCenterController(client);
    await controller.load();
    expect(controller.state.items, hasLength(1));

    await controller.delete('m1');

    expect(deleted, isTrue);
    expect(controller.state.items, isEmpty);
  });

  test('a failed delete leaves the memory on screen', () async {
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient((http.Request request) async {
        if (request.method == 'DELETE') {
          return http.Response('', 500);
        }
        return http.Response(jsonEncode(<Object?>[_memory()]), 200);
      }),
    );
    final MemoryCenterController controller = MemoryCenterController(client);
    await controller.load();

    await controller.delete('m1');

    // Never optimistic: showing it gone when it is not is the one thing a
    // delete screen must not do.
    expect(controller.state.items, hasLength(1));
    expect(controller.state.phase, MemoryPhase.failed);
  });

  test('search results are not re-sorted by the client', () async {
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient((http.Request request) async {
        return http.Response(
          jsonEncode(<String, Object?>{
            'results': <Object?>[
              <String, Object?>{'memory': _memory(id: 'b', title: 'Second')},
              <String, Object?>{'memory': _memory(id: 'a', title: 'First')},
            ],
          }),
          200,
        );
      }),
    );
    final MemoryCenterController controller = MemoryCenterController(client);

    await controller.search('tea');

    // Server order preserved: ranking is the server's and re-sorting would
    // silently override it.
    expect(
      controller.state.items.map((MemoryItem m) => m.id).toList(),
      <String>['b', 'a'],
    );
  });

  test('clearing a search reloads the full list', () async {
    int listCalls = 0;
    final PulseApiClient client = PulseApiClient(
      config: _config,
      httpClient: MockClient((http.Request request) async {
        listCalls += 1;
        return http.Response(jsonEncode(<Object?>[_memory()]), 200);
      }),
    );
    final MemoryCenterController controller = MemoryCenterController(client);

    await controller.search('   ');

    expect(listCalls, 1);
    expect(controller.state.isSearching, isFalse);
  });

  test('an unindexed memory is described honestly', () {
    final MemoryItem item = MemoryItem.fromJson(
      Map<String, dynamic>.from(_memory()),
    );

    // The flag reports embedding presence, not index availability.
    expect(item.isIndexed, isFalse);
    expect(item.searchabilityLabel, 'Not yet searchable by meaning');
  });
}
