import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/files/document_picker.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/documents/document_controller.dart';
import 'package:pulse_client/features/documents/document_models.dart';

import 'image_test_support.dart';

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

String _frame(String event, Map<String, Object?> data) =>
    'event: $event\ndata: ${jsonEncode(data)}\n\n';

final String _friday = <String>[
  _frame('response_started', <String, Object?>{}),
  _frame('text_delta', <String, Object?>{'text': 'Fri'}),
  _frame('text_delta', <String, Object?>{'text': 'day.'}),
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

/// A scripted server: [routes] maps "METHOD /path" to a status and body.
class _Server {
  _Server(this.routes);

  final Map<String, (int, String)> routes;
  final List<String> calls = <String>[];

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

class _FakePicker implements DocumentPicker {
  PickedDocument? next;

  @override
  Future<PickedDocument?> pick() async => next;
}

PickedDocument _file(String name, {int? size}) {
  final Uint8List bytes = Uint8List.fromList(<int>[1, 2, 3]);
  return PickedDocument(
    name: name,
    size: size ?? bytes.length,
    readBytes: () async => bytes,
  );
}

DocumentsController _controller(_Server server, {_FakePicker? picker}) =>
    DocumentsController(
      server.client(),
      picker ?? _FakePicker(),
      languageCode: () => 'en',
      pollInterval: null,
    );

void main() {
  test('loading lists the remembered documents', () async {
    final _Server server = _Server(<String, (int, String)>{
      'GET /v1/documents': (200, jsonEncode(<Object?>[_summary()])),
    });
    final DocumentsController controller = _controller(server);

    await controller.load();

    expect(controller.state.phase, DocumentsPhase.ready);
    expect(controller.state.items.single.displayTitle, 'Contract.pdf');
  });

  test('a switched-off memory is disabled, not empty', () async {
    final _Server server = _Server(<String, (int, String)>{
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
    final DocumentsController controller = _controller(server);

    await controller.load();

    expect(controller.state.phase, DocumentsPhase.disabled);
    expect(controller.state.items, isEmpty);
  });

  test('a failed load says so and keeps no items', () async {
    final _Server server = _Server(<String, (int, String)>{});
    final DocumentsController controller = _controller(server);

    await controller.load();

    expect(controller.state.phase, DocumentsPhase.failed);
    expect(controller.state.errorMessage, isNotNull);
  });

  test('answering once streams the answer and then goes idle', () async {
    final _Server server = _Server(<String, (int, String)>{
      'POST /v1/documents/ask': (200, _friday),
    });
    final DocumentsController controller = _controller(server);

    await controller.askOnce(_file('Contract.pdf'), 'When is it due?');

    expect(controller.state.answer, 'Friday.');
    expect(controller.state.answeredAbout, 'Contract.pdf');
    expect(controller.state.work, DocumentsWork.idle);
    expect(controller.state.errorMessage, isNull);
    // Nothing was remembered, so nothing was listed.
    expect(server.calls, <String>['POST /v1/documents/ask']);
  });

  test('a file over the limit is refused before anything is sent', () async {
    final _Server server = _Server(<String, (int, String)>{});
    final DocumentsController controller = _controller(server);

    await controller.askOnce(
      _file('Big.pdf', size: maxDocumentBytes + 1),
      'What?',
    );

    expect(controller.state.errorMessage, 'That file is larger than 10 MB.');
    expect(server.calls, isEmpty);
    expect(controller.state.work, DocumentsWork.idle);
  });

  test('a picture over the picture limit is refused before anything is sent',
      () async {
    final _Server server = _Server(<String, (int, String)>{});
    final DocumentsController controller = _controller(server);

    await controller.askOnce(
      _file('Photo.JPG', size: maxImageBytes + 1),
      'What?',
    );

    expect(
      controller.state.errorMessage,
      'That picture is larger than 3 MB. Send a smaller one.',
    );
    expect(server.calls, isEmpty);
  });

  test('a large phone photo is shrunk and sent instead of refused', () async {
    final _Server server = _Server(<String, (int, String)>{
      'POST /v1/documents/ask': (200, _friday),
    });
    final DocumentsController controller = _controller(server);
    final Uint8List photo = noisyJpeg();

    await controller.askOnce(
      PickedDocument(
        name: 'Photo.jpg',
        // Declared just over the picture limit, as the picker would report it.
        size: maxImageBytes + 1,
        readBytes: () async => photo,
      ),
      'What does it say?',
    );

    expect(controller.state.errorMessage, isNull);
    expect(controller.state.answer, 'Friday.');
    expect(server.calls, <String>['POST /v1/documents/ask']);
  });

  test('an empty file is refused before anything is sent', () async {
    final _Server server = _Server(<String, (int, String)>{});
    final DocumentsController controller = _controller(server);

    await controller.remember(_file('Empty.pdf', size: 0));

    expect(controller.state.errorMessage, 'That file is empty.');
    expect(server.calls, isEmpty);
  });

  test('a refusal from the server is shown in its own words', () async {
    final _Server server = _Server(<String, (int, String)>{
      'POST /v1/documents/ask': (
        422,
        jsonEncode(<String, Object?>{
          'detail': <String, Object?>{
            'error': 'DOCUMENT_REJECTED',
            'reason': 'ENCRYPTED',
            'message': 'That file is password-protected.',
          },
        }),
      ),
    });
    final DocumentsController controller = _controller(server);

    await controller.askOnce(_file('Locked.pdf'), 'What?');

    expect(controller.state.errorMessage, 'That file is password-protected.');
    expect(controller.state.hasAnswer, isFalse);
  });

  test('remembering sends the file and then reloads the list', () async {
    final _Server server = _Server(<String, (int, String)>{
      'POST /v1/documents': (
        201,
        jsonEncode(<String, Object?>{
          'document_id': 'doc-1',
          'title': 'Notes.docx',
          'chunks': 2,
          'searchable': false,
        }),
      ),
      'GET /v1/documents': (
        200,
        jsonEncode(<Object?>[_summary(searchable: false)]),
      ),
    });
    final DocumentsController controller = _controller(server);

    final bool accepted = await controller.remember(_file('Notes.docx'));

    expect(accepted, isTrue);
    expect(server.calls, <String>['POST /v1/documents', 'GET /v1/documents']);
    expect(controller.state.items.single.searchable, isFalse);
    expect(controller.state.phase, DocumentsPhase.ready);
  });

  test('a document still being indexed cannot be asked about', () async {
    final _Server server = _Server(<String, (int, String)>{});
    final DocumentsController controller = _controller(server);
    const DocumentItem item = DocumentItem(
      id: 'doc-1',
      title: 'Notes.docx',
      chunks: 4,
      indexedChunks: 1,
      searchable: false,
      createdAt: null,
    );

    await controller.askAbout(item, 'What?');

    expect(server.calls, isEmpty);
    expect(controller.state.errorMessage, contains('still reading'));
  });

  test('asking about a remembered document streams the answer', () async {
    final _Server server = _Server(<String, (int, String)>{
      'POST /v1/documents/doc-1/ask': (200, _friday),
    });
    final DocumentsController controller = _controller(server);
    final DocumentItem item =
        DocumentItem.fromJson(_summary()..remove('indexed_chunks'));

    await controller.askAbout(item, 'When?');

    expect(controller.state.answer, 'Friday.');
    expect(controller.state.answeredAbout, 'Contract.pdf');
  });

  test('forgetting removes the document only once the server agrees',
      () async {
    final _Server server = _Server(<String, (int, String)>{
      'GET /v1/documents': (200, jsonEncode(<Object?>[_summary()])),
      'DELETE /v1/documents/doc-1': (500, '{}'),
    });
    final DocumentsController controller = _controller(server);
    await controller.load();
    final DocumentItem item = controller.state.items.single;

    await controller.delete(item);

    // Still listed, and the person is told.
    expect(controller.state.items, hasLength(1));
    expect(controller.state.errorMessage, isNotNull);

    final _Server working = _Server(<String, (int, String)>{
      'GET /v1/documents': (200, jsonEncode(<Object?>[_summary()])),
      'DELETE /v1/documents/doc-1': (204, ''),
    });
    final DocumentsController second = _controller(working);
    await second.load();
    await second.delete(second.state.items.single);

    expect(second.state.items, isEmpty);
  });

  test('backing out of the chooser picks nothing', () async {
    final _Server server = _Server(<String, (int, String)>{});
    final DocumentsController controller = _controller(server);

    expect(await controller.pickFile(), isNull);
  });
}
