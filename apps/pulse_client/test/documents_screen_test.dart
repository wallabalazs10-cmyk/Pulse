import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/files/document_picker.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/documents/document_controller.dart';
import 'package:pulse_client/features/documents/documents_screen.dart';

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

String _frame(String event, Map<String, Object?> data) =>
    'event: $event\ndata: ${jsonEncode(data)}\n\n';

final String _friday = <String>[
  _frame('response_started', <String, Object?>{}),
  _frame('text_delta', <String, Object?>{'text': 'It is due on Friday.'}),
  _frame('response_completed', <String, Object?>{}),
].join();

Map<String, Object?> _summary({
  String id = 'doc-1',
  String title = 'Contract.pdf',
  bool searchable = true,
}) =>
    <String, Object?>{
      'document_id': id,
      'title': title,
      'chunks': 4,
      'indexed_chunks': searchable ? 4 : 1,
      'searchable': searchable,
      'created_at': '2026-10-10T10:00:00Z',
    };

class _Harness {
  _Harness(this.routes);

  final Map<String, (int, String)> routes;
  final List<String> calls = <String>[];
  PickedDocument? chosen;

  PulseApiClient client() => PulseApiClient(
        config: _config,
        deviceLanguage: () => 'en',
        httpClient: MockClient.streaming(
          (http.BaseRequest request, http.ByteStream body) async {
            await body.drain<void>();
            final String key = '${request.method} ${request.url.path}';
            calls.add(key);
            final (int, String) reply = routes[key] ?? (404, '{}');
            return http.StreamedResponse(
              Stream<List<int>>.value(utf8.encode(reply.$2)),
              reply.$1,
            );
          },
        ),
      );
}

class _Picker implements DocumentPicker {
  _Picker(this._harness);

  final _Harness _harness;

  @override
  Future<PickedDocument?> pick() async => _harness.chosen;
}

Widget _app(_Harness harness) => ProviderScope(
      overrides: <Override>[
        documentsControllerProvider.overrideWith(
          (ref) => DocumentsController(
            harness.client(),
            _Picker(harness),
            languageCode: () => 'en',
            pollInterval: null,
          ),
        ),
      ],
      child: const MaterialApp(home: DocumentsScreen()),
    );

PickedDocument _file(String name) {
  final Uint8List bytes = Uint8List.fromList(<int>[1, 2, 3]);
  return PickedDocument(
    name: name,
    size: bytes.length,
    readBytes: () async => bytes,
  );
}

/// The fake server answers on microtasks, but a few short real-time turns,
/// each followed by a pump, let every stream finish before the next step.
Future<void> _settle(WidgetTester tester) async {
  for (int i = 0; i < 4; i++) {
    await tester.runAsync<void>(
      () => Future<void>.delayed(const Duration(milliseconds: 20)),
    );
    await tester.pump(const Duration(milliseconds: 50));
  }
}

void main() {
  testWidgets('an empty list says nothing is remembered', (
    WidgetTester tester,
  ) async {
    final _Harness harness = _Harness(<String, (int, String)>{
      'GET /v1/documents': (200, '[]'),
    });
    await tester.pumpWidget(_app(harness));
    await _settle(tester);

    expect(find.byKey(const Key('documents-empty')), findsOneWidget);
    expect(find.byKey(const Key('choose-file')), findsOneWidget);
  });

  testWidgets('a switched-off memory is explained, not shown as empty', (
    WidgetTester tester,
  ) async {
    final _Harness harness = _Harness(<String, (int, String)>{
      'GET /v1/documents': (
        403,
        jsonEncode(<String, Object?>{
          'detail': <String, Object?>{
            'error': 'PERMISSION_REQUIRED',
            'capability': 'LONG_TERM_MEMORY',
          },
        }),
      ),
    });
    await tester.pumpWidget(_app(harness));
    await _settle(tester);

    expect(find.byKey(const Key('documents-disabled')), findsOneWidget);
    expect(find.byKey(const Key('documents-empty')), findsNothing);
    // Asking once still works with memory off.
    expect(find.byKey(const Key('choose-file')), findsOneWidget);
  });

  testWidgets('remembered documents show whether they are ready', (
    WidgetTester tester,
  ) async {
    final _Harness harness = _Harness(<String, (int, String)>{
      'GET /v1/documents': (
        200,
        jsonEncode(<Object?>[
          _summary(),
          _summary(id: 'doc-2', title: 'Notes.docx', searchable: false),
        ]),
      ),
    });
    await tester.pumpWidget(_app(harness));
    await _settle(tester);

    expect(find.text('Contract.pdf'), findsOneWidget);
    expect(find.text('Ready to ask'), findsOneWidget);
    expect(find.text('Notes.docx'), findsOneWidget);
    expect(find.text('Indexing (1 of 4)…'), findsOneWidget);
  });

  testWidgets('a chosen file can be answered once, and the answer appears', (
    WidgetTester tester,
  ) async {
    final _Harness harness = _Harness(<String, (int, String)>{
      'GET /v1/documents': (200, '[]'),
      'POST /v1/documents/ask': (200, _friday),
    })
      ..chosen = _file('Contract.pdf');
    await tester.pumpWidget(_app(harness));
    await _settle(tester);

    await tester.tap(find.byKey(const Key('choose-file')));
    await _settle(tester);
    // The question is required to answer once.
    expect(
      tester.widget<FilledButton>(find.byKey(const Key('ask-file'))).onPressed,
      isNull,
    );

    await tester.enterText(
      find.byKey(const Key('question-field')),
      'When is it due?',
    );
    await tester.pump();
    await tester.tap(find.byKey(const Key('ask-file')));
    await _settle(tester);

    expect(find.text('It is due on Friday.'), findsOneWidget);
    expect(harness.calls, contains('POST /v1/documents/ask'));
    // Answering once keeps nothing: the list was loaded once, at the start.
    expect(
      harness.calls.where((String call) => call == 'GET /v1/documents'),
      hasLength(1),
    );
  });

  testWidgets('a chosen file can be remembered without a question', (
    WidgetTester tester,
  ) async {
    final _Harness harness = _Harness(<String, (int, String)>{
      'GET /v1/documents': (200, '[]'),
      'POST /v1/documents': (
        201,
        jsonEncode(<String, Object?>{
          'document_id': 'doc-1',
          'title': 'Contract.pdf',
          'chunks': 4,
          'searchable': false,
        }),
      ),
    })
      ..chosen = _file('Contract.pdf');
    await tester.pumpWidget(_app(harness));
    await _settle(tester);

    await tester.tap(find.byKey(const Key('choose-file')));
    await _settle(tester);
    await tester.tap(find.byKey(const Key('remember-file')));
    await _settle(tester);

    expect(harness.calls, contains('POST /v1/documents'));
    // The list is read again after remembering.
    expect(
      harness.calls.where((String call) => call == 'GET /v1/documents'),
      hasLength(2),
    );
  });

  testWidgets('forgetting a document asks first, then removes it', (
    WidgetTester tester,
  ) async {
    final _Harness harness = _Harness(<String, (int, String)>{
      'GET /v1/documents': (200, jsonEncode(<Object?>[_summary()])),
      'DELETE /v1/documents/doc-1': (204, ''),
    });
    await tester.pumpWidget(_app(harness));
    await _settle(tester);

    await tester.tap(find.byTooltip('Forget this document'));
    await _settle(tester);
    expect(find.text('Forget this document?'), findsOneWidget);
    expect(harness.calls, isNot(contains('DELETE /v1/documents/doc-1')));

    await tester.tap(find.text('Forget it'));
    await _settle(tester);

    expect(harness.calls, contains('DELETE /v1/documents/doc-1'));
    expect(find.text('Contract.pdf'), findsNothing);
    expect(find.byKey(const Key('documents-empty')), findsOneWidget);
  });
}
