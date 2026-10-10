import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/errors/app_exception.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/documents/document_models.dart';

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

String _frame(String event, Map<String, Object?> data) =>
    'event: $event\ndata: ${jsonEncode(data)}\n\n';

String _answer(List<String> pieces, {bool complete = true}) => <String>[
      _frame('response_started', <String, Object?>{}),
      for (final String piece in pieces)
        _frame('text_delta', <String, Object?>{'text': piece}),
      if (complete) _frame('response_completed', <String, Object?>{}),
    ].join();

http.StreamedResponse _reply(String body, int status) =>
    http.StreamedResponse(Stream<List<int>>.value(utf8.encode(body)), status);

/// Every request the fake server saw, with its body.
class _Seen {
  _Seen(this.request, this.body);

  final http.BaseRequest request;
  final List<int> body;
}

PulseApiClient _client(
  List<_Seen> seen,
  http.StreamedResponse Function(http.BaseRequest request) respond,
) {
  return PulseApiClient(
    config: _config,
    deviceLanguage: () => 'hu',
    httpClient: MockClient.streaming(
      (http.BaseRequest request, http.ByteStream body) async {
        seen.add(_Seen(request, await body.toBytes()));
        return respond(request);
      },
    ),
  );
}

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

String _rejected(String reason, String message) => jsonEncode(
      <String, Object?>{
        'detail': <String, Object?>{
          'error': 'DOCUMENT_REJECTED',
          'reason': reason,
          'message': message,
        },
      },
    );

void main() {
  final Uint8List file = Uint8List.fromList(<int>[1, 2, 3, 4]);

  test('asking about a file sends the bytes and decodes the headers', () async {
    final List<_Seen> seen = <_Seen>[];
    final PulseApiClient client = _client(
      seen,
      (_) => _reply(_answer(<String>['Pén', 'tek.']), 200),
    );

    final List<String> pieces = await client
        .askAboutFile(
          bytes: file,
          filename: 'Szerződés.pdf',
          question: 'Mikor a határidő?',
        )
        .toList();

    expect(pieces.join(), 'Péntek.');
    final http.BaseRequest request = seen.single.request;
    expect(request.method, 'POST');
    expect(request.url.path, '/v1/documents/ask');
    expect(seen.single.body, file);
    expect(request.headers['content-type'], 'application/octet-stream');
    expect(request.headers['accept'], 'text/event-stream');
    expect(request.headers['x-pulse-language'], 'hu');
    // ASCII on the wire; the server decodes it as UTF-8.
    expect(
      Uri.decodeComponent(request.headers['x-pulse-filename']!),
      'Szerződés.pdf',
    );
    expect(
      Uri.decodeComponent(request.headers['x-pulse-question']!),
      'Mikor a határidő?',
    );
    expect(request.headers['x-pulse-filename'], isNot(contains('ő')));
  });

  test('a refused file carries the servers sentence untouched', () async {
    final PulseApiClient client = _client(
      <_Seen>[],
      (_) => _reply(
        _rejected('IMAGE_NO_TEXT', 'Nem találtam szöveget ezen a képen.'),
        422,
      ),
    );

    await expectLater(
      client
          .askAboutFile(bytes: file, filename: 'a.png', question: 'Mi ez?')
          .toList(),
      throwsA(
        isA<DocumentRejectedException>()
            .having(
              (DocumentRejectedException e) => e.message,
              'message',
              'Nem találtam szöveget ezen a képen.',
            )
            .having(
              (DocumentRejectedException e) => e.reason,
              'reason',
              'IMAGE_NO_TEXT',
            ),
      ),
    );
  });

  test('a switched-off memory is a permission error, not a rejection', () async {
    final PulseApiClient client = _client(
      <_Seen>[],
      (_) => _reply(
        jsonEncode(<String, Object?>{
          'detail': <String, Object?>{
            'error': 'PERMISSION_REQUIRED',
            'capability': 'LONG_TERM_MEMORY',
          },
        }),
        403,
      ),
    );

    await expectLater(
      client.rememberDocument(bytes: file, filename: 'a.pdf'),
      throwsA(isA<PermissionRequiredException>()),
    );
  });

  test('an answer that stops before it completes is reported as cut off',
      () async {
    final PulseApiClient client = _client(
      <_Seen>[],
      (_) => _reply(_answer(<String>['Half'], complete: false), 200),
    );

    await expectLater(
      client
          .askAboutFile(bytes: file, filename: 'a.pdf', question: 'Q?')
          .toList(),
      throwsA(isA<ApiUnavailableException>()),
    );
  });

  test('an error event mid-answer is thrown with its message', () async {
    final PulseApiClient client = _client(
      <_Seen>[],
      (_) => _reply(
        <String>[
          _frame('response_started', <String, Object?>{}),
          _frame('text_delta', <String, Object?>{'text': 'Par'}),
          _frame('error', <String, Object?>{
            'code': 'PROVIDER_UNAVAILABLE',
            'message': 'I couldn\'t reach my language model just now.',
          }),
        ].join(),
        200,
      ),
    );

    await expectLater(
      client
          .askAboutFile(bytes: file, filename: 'a.pdf', question: 'Q?')
          .toList(),
      throwsA(
        isA<AppException>().having(
          (AppException e) => e.message,
          'message',
          contains('language model'),
        ),
      ),
    );
  });

  test('remembering a file posts the bytes and returns the document', () async {
    final List<_Seen> seen = <_Seen>[];
    final PulseApiClient client = _client(
      seen,
      (_) => _reply(
        jsonEncode(<String, Object?>{
          'document_id': 'doc-9',
          'title': 'Notes.docx',
          'chunks': 3,
          'searchable': false,
        }),
        201,
      ),
    );

    final DocumentItem item =
        await client.rememberDocument(bytes: file, filename: 'Notes.docx');

    expect(item.id, 'doc-9');
    expect(item.searchable, isFalse);
    expect(item.statusLabel, contains('Indexing'));
    expect(seen.single.request.url.path, '/v1/documents');
    expect(seen.single.body, file);
    expect(seen.single.request.headers['x-pulse-filename'], 'Notes.docx');
  });

  test('the list is parsed', () async {
    final PulseApiClient client = _client(
      <_Seen>[],
      (_) => _reply(
        jsonEncode(<Object?>[_summary(), _summary(id: 'doc-2', searchable: false)]),
        200,
      ),
    );

    final List<DocumentItem> items = await client.listDocuments();

    expect(items, hasLength(2));
    expect(items.first.displayTitle, 'Contract.pdf');
    expect(items.first.statusLabel, 'Ready to ask');
    expect(items.last.searchable, isFalse);
    expect(items.last.statusLabel, 'Indexing (1 of 4)…');
  });

  test('asking about a remembered document sends the question as json',
      () async {
    final List<_Seen> seen = <_Seen>[];
    final PulseApiClient client =
        _client(seen, (_) => _reply(_answer(<String>['Friday.']), 200));

    final String answer = (await client
            .askAboutDocument('doc-1', 'When is it due?')
            .toList())
        .join();

    expect(answer, 'Friday.');
    expect(seen.single.request.url.path, '/v1/documents/doc-1/ask');
    expect(
      jsonDecode(utf8.decode(seen.single.body)),
      <String, Object?>{'question': 'When is it due?'},
    );
    expect(seen.single.request.headers['x-pulse-language'], 'hu');
  });

  test('forgetting a document sends a delete', () async {
    final List<_Seen> seen = <_Seen>[];
    final PulseApiClient client = _client(seen, (_) => _reply('', 204));

    await client.deleteDocument('doc-1');

    expect(seen.single.request.method, 'DELETE');
    expect(seen.single.request.url.path, '/v1/documents/doc-1');
  });
}
