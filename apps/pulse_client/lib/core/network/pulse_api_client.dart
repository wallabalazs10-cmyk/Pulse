import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';
import 'dart:ui' show PlatformDispatcher;

import 'package:flutter/foundation.dart' show TargetPlatform, defaultTargetPlatform, kIsWeb;

import 'package:http/http.dart' as http;

import '../../features/documents/document_models.dart';
import '../../features/memory/memory_models.dart';
import '../../features/permissions/permission_models.dart';
import '../../platform/android/device_actions.dart';
import '../auth/auth_token_provider.dart';
import '../config/app_config.dart';
import '../errors/app_exception.dart';
import '../time/local_time.dart';
import 'beta_pause_client.dart';
import 'health_status.dart';

/// Transport client for the Pulse API.
///
/// This is the only place in the client permitted to perform HTTP calls.
/// Feature code depends on repositories/providers, never on `http` directly
/// (Repository Blueprint §5.2). No provider SDK and no credential belongs here.
class PulseApiClient {
  PulseApiClient({
    required AppConfig config,
    AuthTokenProvider tokens = const NoAuthTokenProvider(),
    http.Client? httpClient,
    String Function()? deviceLanguage,
    DateTime Function()? now,
    bool Function()? carMode,
  })  : _config = config,
        _tokens = tokens,
        _httpClient = BetaPauseAwareClient(httpClient ?? http.Client()),
        _deviceLanguage = deviceLanguage ??
            (() => PlatformDispatcher.instance.locale.languageCode),
        _now = now ?? DateTime.now,
        _carMode = carMode ?? _never;

  final AppConfig _config;
  final AuthTokenProvider _tokens;
  final http.Client _httpClient;

  /// The phone's language, sent so the server words its answers and refusals
  /// in it.
  final String Function() _deviceLanguage;

  /// The phone's clock, sent with every turn so the server can resolve "this
  /// afternoon" or "next Friday" against the person's own date and offset.
  final DateTime Function() _now;

  /// Whether the person has turned car mode on; asked for each turn, so
  /// switching it takes effect from the next message.
  final bool Function() _carMode;

  static bool _never() => false;

  static const Duration _timeout = Duration(seconds: 10);

  /// A file is sent and read (a picture is read by a model) before the first
  /// byte of the answer comes back, so this is longer than [_timeout].
  static const Duration _uploadTimeout = Duration(seconds: 90);

  /// A copy of a person's whole history is built from several tables and can
  /// be large, so it gets longer than an ordinary call.
  static const Duration _exportTimeout = Duration(seconds: 60);

  /// Fetches service health. Used by the Task 01 shell to prove connectivity.
  Future<HealthStatus> fetchHealth() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/health');

    try {
      final http.Response response =
          await _httpClient.get(uri).timeout(_timeout);

      if (response.statusCode != 200) {
        throw ApiUnavailableException(
          _statusMessage(response.statusCode),
        );
      }

      final Object? decoded = jsonDecode(response.body);
      if (decoded is! Map<String, dynamic>) {
        throw const ApiUnavailableException(
          'Pulse API returned an unexpected response shape.',
        );
      }

      return HealthStatus.fromJson(decoded);
    } on AppException {
      rethrow;
    } on TimeoutException {
      throw const ApiUnavailableException('Pulse API did not respond in time.');
    } catch (error) {
      throw ApiUnavailableException('Could not reach the Pulse API: $error');
    }
  }

  /// Starts a conversation and returns its id.
  Future<String> createConversation() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/conversations');

    try {
      final http.Response response = await _httpClient
          .post(uri, headers: await _headers(), body: jsonEncode(<String, Object?>{}))
          .timeout(_timeout);

      if (response.statusCode != 201) {
        throw ApiUnavailableException(
          'Could not start a conversation (status ${response.statusCode}).',
        );
      }

      final Object? decoded = jsonDecode(response.body);
      if (decoded is! Map<String, dynamic> || decoded['id'] is! String) {
        throw const ApiUnavailableException(
          'Pulse API returned an unexpected response shape.',
        );
      }
      return decoded['id'] as String;
    } on AppException {
      rethrow;
    } on TimeoutException {
      throw const ApiUnavailableException('Pulse API did not respond in time.');
    } catch (error) {
      throw ApiUnavailableException('Could not reach the Pulse API: $error');
    }
  }

  /// Streams a turn as server-sent events.
  ///
  /// The client decodes the event contract the Brain defines; it does not
  /// invent one. A stream that ends without `response_completed` yields no
  /// completion event, and the controller treats that as a cut-off reply
  /// rather than a finished one.
  ///
  /// [turnId] is the turn's client-generated identity (M8.2), sent as the
  /// server's `turn_id` idempotency key. The caller owns it: the same turn
  /// retried must pass the same value, and this method transmits it unchanged.
  Stream<ConversationEvent> streamTurn({
    required String conversationId,
    required String text,
    required String turnId,
  }) =>
      _eventStream(
        '/v1/conversations/$conversationId/turns/stream',
        <String, Object?>{
          'text': text,
          'turn_id': turnId,
          'local_time': localTimeStamp(_now()),
          if (_carMode()) 'car_mode': true,
        },
      );

  /// The second request of a calendar question: what the phone found, sent so
  /// the server can answer from it (Step 2).
  ///
  /// [queryId] is the one-use id the server put in its `read_calendar` request.
  /// [status] is `ok`, `denied`, `cancelled`, `permission_required` or
  /// `unavailable`; [entries] is empty unless it is `ok`. The server uses them
  /// for one answer and stores nothing, so there is nothing to retry or replay
  /// here: the stream is the whole of it.
  Stream<ConversationEvent> streamDeviceResult({
    required String conversationId,
    required String queryId,
    required String status,
    List<CalendarEntry> entries = const <CalendarEntry>[],
  }) =>
      _eventStream(
        '/v1/conversations/$conversationId/device-results/stream',
        <String, Object?>{
          'query_id': queryId,
          'status': status,
          'entries': <Map<String, Object?>>[
            for (final CalendarEntry entry in entries) entry.toJson(),
          ],
          'local_time': localTimeStamp(_now()),
        },
      );

  /// POSTs [body] to [path] and decodes the server-sent events that come back.
  Stream<ConversationEvent> _eventStream(
    String path,
    Map<String, Object?> body,
  ) async* {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}$path');

    final http.Request request = http.Request('POST', uri)
      ..headers.addAll(<String, String>{
        ...await _headers(),
        'accept': 'text/event-stream',
      })
      ..body = jsonEncode(body);

    late final http.StreamedResponse response;
    try {
      response = await _httpClient.send(request).timeout(_timeout);
    } on AppException {
      rethrow;
    } on TimeoutException {
      throw const ApiUnavailableException('Pulse API did not respond in time.');
    } catch (error) {
      throw ApiUnavailableException('Could not reach the Pulse API: $error');
    }

    if (response.statusCode != 200) {
      throw ApiUnavailableException(
        _statusMessage(response.statusCode),
      );
    }

    String eventName = '';
    await for (final String line in response.stream
        .transform(utf8.decoder)
        .transform(const LineSplitter())) {
      if (line.startsWith('event:')) {
        eventName = line.substring(6).trim();
        continue;
      }
      if (!line.startsWith('data:')) {
        continue;
      }

      final ConversationEvent? event =
          ConversationEvent.decode(eventName, line.substring(5).trim());
      if (event != null) {
        yield event;
      }
    }
  }

  /// Headers for an outbound request, including the bearer token when signed in.
  ///
  /// Fetched per request rather than cached: a token can expire mid-session,
  /// and a cached header would keep sending the stale one until the app
  /// restarted.
  Future<Map<String, String>> _headers() async {
    final String? token = await _tokens.accessToken();
    return <String, String>{
      'content-type': 'application/json',
      if (token != null && token.isNotEmpty) 'authorization': 'Bearer $token',
    };
  }


  // --- Memory Center (TASK 21) -------------------------------------------

  /// Lists memories, newest first.
  Future<List<MemoryItem>> listMemories({String? category}) async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/memories').replace(
      queryParameters: category == null ? null : <String, String>{'category': category},
    );
    final List<dynamic> rows = await _getList(uri);
    return rows
        .whereType<Map<String, dynamic>>()
        .map(MemoryItem.fromJson)
        .toList();
  }

  /// Searches memories.
  ///
  /// The server decides whether this runs semantically or as a filter; the
  /// client passes the text and renders what comes back. Ranking belongs to the
  /// server, and re-sorting here would silently override it.
  Future<List<MemoryItem>> searchMemories(String query) async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/memories/search')
        .replace(queryParameters: <String, String>{'q': query});
    final Map<String, dynamic> body = await _getObject(uri);
    final Object? results = body['results'];
    if (results is! List<dynamic>) {
      return const <MemoryItem>[];
    }
    return results
        .whereType<Map<String, dynamic>>()
        .map(
          (Map<String, dynamic> entry) =>
              MemoryItem.fromJson(entry['memory'] as Map<String, dynamic>),
        )
        .toList();
  }

  /// Edits a memory. Only the fields supplied are changed.
  Future<MemoryItem> editMemory(
    String memoryId, {
    String? title,
    String? summary,
    int? importance,
  }) async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/memories/$memoryId');
    final Map<String, Object?> payload = <String, Object?>{
      if (title != null) 'title': title,
      if (summary != null) 'summary': summary,
      if (importance != null) 'importance': importance,
    };
    return MemoryItem.fromJson(
      await _sendObject('PATCH', uri, payload, expected: 200),
    );
  }

  /// Deletes one memory. Content is purged server-side.
  Future<void> deleteMemory(String memoryId) async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/memories/$memoryId');
    await _send('DELETE', uri, expected: 204);
  }

  /// Deletes every memory.
  Future<int> deleteAllMemories() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/memories');
    final Map<String, dynamic> body =
        await _sendObject('DELETE', uri, null, expected: 200);
    return body['deleted'] as int? ?? 0;
  }

  /// A copy of everything Pulse holds about the person: the server's JSON file,
  /// as bytes so it is saved exactly as sent.
  Future<Uint8List> exportData() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/privacy/export');
    try {
      final http.Response response = await _httpClient
          .get(uri, headers: await _headers())
          .timeout(_exportTimeout);
      _guard(response.statusCode, response.body);
      return response.bodyBytes;
    } on AppException {
      rethrow;
    } on TimeoutException {
      throw const ApiUnavailableException('Pulse API did not respond in time.');
    } catch (error) {
      throw ApiUnavailableException('Could not reach the Pulse API: $error');
    }
  }

  /// Deletes the person's account and everything it owns. Permanent.
  Future<void> deleteAccount() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/privacy/account');
    await _send('DELETE', uri, expected: 204);
  }

  /// Deletes every conversation the person has. Returns how many.
  Future<int> deleteConversations() async {
    final Uri uri =
        Uri.parse('${_config.apiBaseUrl}/v1/privacy/conversations');
    final Map<String, dynamic> body =
        await _sendObject('DELETE', uri, null, expected: 200);
    return body['deleted'] as int? ?? 0;
  }

  /// Why Pulse holds a memory.
  Future<MemoryExplanation> explainMemory(String memoryId) async {
    final Uri uri =
        Uri.parse('${_config.apiBaseUrl}/v1/memories/$memoryId/explain');
    return MemoryExplanation.fromJson(await _getObject(uri));
  }

  /// The memory's edit history.
  Future<List<MemoryRevision>> memoryRevisions(String memoryId) async {
    final Uri uri =
        Uri.parse('${_config.apiBaseUrl}/v1/memories/$memoryId/revisions');
    final List<dynamic> rows = await _getList(uri);
    return rows
        .whereType<Map<String, dynamic>>()
        .map(MemoryRevision.fromJson)
        .toList();
  }

  // --- Shared request plumbing -------------------------------------------

  Future<List<dynamic>> _getList(Uri uri) async {
    final Object? decoded = jsonDecode(await _rawGet(uri));
    if (decoded is! List<dynamic>) {
      throw const ApiUnavailableException(
        'Pulse API returned an unexpected response shape.',
      );
    }
    return decoded;
  }

  Future<Map<String, dynamic>> _getObject(Uri uri) async {
    final Object? decoded = jsonDecode(await _rawGet(uri));
    if (decoded is! Map<String, dynamic>) {
      throw const ApiUnavailableException(
        'Pulse API returned an unexpected response shape.',
      );
    }
    return decoded;
  }

  Future<String> _rawGet(Uri uri) async {
    try {
      final http.Response response =
          await _httpClient.get(uri, headers: await _headers()).timeout(_timeout);
      _guard(response.statusCode, response.body);
      return response.body;
    } on AppException {
      rethrow;
    } on TimeoutException {
      throw const ApiUnavailableException('Pulse API did not respond in time.');
    } catch (error) {
      throw ApiUnavailableException('Could not reach the Pulse API: $error');
    }
  }

  Future<Map<String, dynamic>> _sendObject(
    String method,
    Uri uri,
    Map<String, Object?>? payload, {
    required int expected,
  }) async {
    final String body = await _send(method, uri, payload: payload, expected: expected);
    final Object? decoded = jsonDecode(body);
    if (decoded is! Map<String, dynamic>) {
      throw const ApiUnavailableException(
        'Pulse API returned an unexpected response shape.',
      );
    }
    return decoded;
  }

  Future<String> _send(
    String method,
    Uri uri, {
    Map<String, Object?>? payload,
    required int expected,
  }) async {
    try {
      final http.Request request = http.Request(method, uri)
        ..headers.addAll(await _headers());
      if (payload != null) {
        request.body = jsonEncode(payload);
      }
      final http.StreamedResponse streamed =
          await _httpClient.send(request).timeout(_timeout);
      final String body = await streamed.stream.bytesToString();
      _guard(streamed.statusCode, body);
      if (streamed.statusCode != expected && streamed.statusCode >= 400) {
        throw ApiUnavailableException(
          _statusMessage(streamed.statusCode),
        );
      }
      return body;
    } on AppException {
      rethrow;
    } on TimeoutException {
      throw const ApiUnavailableException('Pulse API did not respond in time.');
    } catch (error) {
      throw ApiUnavailableException('Could not reach the Pulse API: $error');
    }
  }

  /// Turns a 403 into a distinct exception.
  ///
  /// Without this a denied capability arrives as a generic failure and the
  /// Memory Center shows "you have no memories" to someone who has plenty and
  /// has simply switched the feature off.
  void _guard(int statusCode, String body) {
    if (statusCode == 409) {
      // The capability exists as a declaration but does nothing in this
      // version. An explanation, not a retry.
      throw const CapabilityUnavailableException(
        "Pulse can't do this yet, so there's nothing to turn on.",
      );
    }

    if (statusCode != 403) {
      if (statusCode >= 400) {
        throw ApiUnavailableException(
          _statusMessage(statusCode),
        );
      }
      return;
    }

    String capability = 'LONG_TERM_MEMORY';
    try {
      final Object? decoded = jsonDecode(body);
      if (decoded is Map<String, dynamic> &&
          decoded['detail'] is Map<String, dynamic>) {
        final Map<String, dynamic> detail =
            decoded['detail'] as Map<String, dynamic>;
        capability = detail['capability'] as String? ?? capability;
      }
    } catch (_) {
      // Shape is best-effort; the 403 itself is what matters.
    }
    throw PermissionRequiredException(
      'Long-term memory is switched off.',
      capability: capability,
    );
  }


  // --- Documents (M14.3) -------------------------------------------------

  /// Answers a question about a file without keeping it.
  ///
  /// Yields the answer in pieces as the server writes it. Nothing about the
  /// file is stored, on the server or here. A refusal arrives as
  /// [DocumentRejectedException] carrying a sentence in the person's language.
  Stream<String> askAboutFile({
    required Uint8List bytes,
    required String filename,
    required String question,
  }) async* {
    final http.Request request = http.Request(
      'POST',
      Uri.parse('${_config.apiBaseUrl}/v1/documents/ask'),
    )
      ..headers.addAll(<String, String>{
        ...await _headers(),
        'content-type': 'application/octet-stream',
        'accept': 'text/event-stream',
        // Headers carry ASCII; the server decodes these as UTF-8.
        'x-pulse-question': Uri.encodeComponent(question),
        'x-pulse-filename': Uri.encodeComponent(filename),
        'x-pulse-language': _deviceLanguage(),
      })
      ..bodyBytes = bytes;
    yield* _answer(request);
  }

  /// Reads a file and keeps what it says, so it can be asked about later.
  ///
  /// Returns at once: the pieces are indexed just after, and the document is
  /// [DocumentItem.searchable] only when that has finished.
  Future<DocumentItem> rememberDocument({
    required Uint8List bytes,
    required String filename,
  }) async {
    final http.Request request = http.Request(
      'POST',
      Uri.parse('${_config.apiBaseUrl}/v1/documents'),
    )
      ..headers.addAll(<String, String>{
        ...await _headers(),
        'content-type': 'application/octet-stream',
        'x-pulse-filename': Uri.encodeComponent(filename),
        'x-pulse-language': _deviceLanguage(),
      })
      ..bodyBytes = bytes;

    try {
      final http.StreamedResponse response =
          await _httpClient.send(request).timeout(_uploadTimeout);
      final String body = await response.stream.bytesToString();
      if (response.statusCode != 201) {
        throw _documentFailure(response.statusCode, body);
      }
      final Object? decoded = jsonDecode(body);
      if (decoded is! Map<String, dynamic>) {
        throw const ApiUnavailableException(
          'Pulse API returned an unexpected response shape.',
        );
      }
      return DocumentItem.fromJson(decoded);
    } on AppException {
      rethrow;
    } on TimeoutException {
      throw const ApiUnavailableException('Pulse API did not respond in time.');
    } catch (error) {
      throw ApiUnavailableException('Could not reach the Pulse API: $error');
    }
  }

  /// The documents Pulse remembers, newest first.
  Future<List<DocumentItem>> listDocuments() async {
    final List<dynamic> rows =
        await _getList(Uri.parse('${_config.apiBaseUrl}/v1/documents'));
    return rows
        .whereType<Map<String, dynamic>>()
        .map(DocumentItem.fromJson)
        .toList();
  }

  /// Answers a question about a document Pulse remembers.
  Stream<String> askAboutDocument(String documentId, String question) async* {
    final http.Request request = http.Request(
      'POST',
      Uri.parse('${_config.apiBaseUrl}/v1/documents/$documentId/ask'),
    )
      ..headers.addAll(<String, String>{
        ...await _headers(),
        'accept': 'text/event-stream',
        'x-pulse-language': _deviceLanguage(),
      })
      ..body = jsonEncode(<String, Object?>{'question': question});
    yield* _answer(request);
  }

  /// Forgets a document and everything read from it.
  Future<void> deleteDocument(String documentId) async {
    await _send(
      'DELETE',
      Uri.parse('${_config.apiBaseUrl}/v1/documents/$documentId'),
      expected: 204,
    );
  }

  /// Sends [request] and yields the text of the answer as it streams in.
  ///
  /// A stream that ends without `response_completed` is a cut-off answer and
  /// is reported as one, not returned as if it were whole.
  Stream<String> _answer(http.Request request) async* {
    late final http.StreamedResponse response;
    try {
      response = await _httpClient.send(request).timeout(_uploadTimeout);
    } on AppException {
      rethrow;
    } on TimeoutException {
      throw const ApiUnavailableException('Pulse API did not respond in time.');
    } catch (error) {
      throw ApiUnavailableException('Could not reach the Pulse API: $error');
    }

    if (response.statusCode != 200) {
      throw _documentFailure(
        response.statusCode,
        await response.stream.bytesToString(),
      );
    }

    bool completed = false;
    String eventName = '';
    await for (final String line in response.stream
        .transform(utf8.decoder)
        .transform(const LineSplitter())) {
      if (line.startsWith('event:')) {
        eventName = line.substring(6).trim();
        continue;
      }
      if (!line.startsWith('data:')) {
        continue;
      }

      final ConversationEvent? event =
          ConversationEvent.decode(eventName, line.substring(5).trim());
      if (event == null) {
        continue;
      }
      if (event.type == ConversationEventType.textDelta) {
        yield event.text;
      } else if (event.type == ConversationEventType.completed) {
        completed = true;
      } else if (event.type == ConversationEventType.error ||
          event.type == ConversationEventType.permissionRequired) {
        throw AppException(event.text);
      }
    }

    if (!completed) {
      throw const ApiUnavailableException(
        'The answer was cut off. Try again.',
      );
    }
  }

  /// Turns a refused document request into the right exception.
  ///
  /// The server's refusals carry a sentence already worded in the person's
  /// language; it is passed through untouched rather than re-worded here.
  AppException _documentFailure(int statusCode, String body) {
    if (statusCode == 403 || statusCode == 409) {
      try {
        _guard(statusCode, body);
      } on AppException catch (error) {
        return error;
      }
    }

    try {
      final Object? decoded = jsonDecode(body);
      if (decoded is Map<String, dynamic> &&
          decoded['detail'] is Map<String, dynamic>) {
        final Map<String, dynamic> detail =
            decoded['detail'] as Map<String, dynamic>;
        final Object? text = detail['message'];
        if (text is String && text.trim().isNotEmpty) {
          final Object? reason = detail['reason'] ?? detail['error'];
          return DocumentRejectedException(
            text,
            reason: reason is String ? reason : '',
          );
        }
      }
    } catch (_) {
      // The shape is best-effort; the status code is what matters then.
    }
    return ApiUnavailableException(_statusMessage(statusCode));
  }

  // --- Permission Center (TASK 22) ---------------------------------------

  /// Every capability and its current state.
  ///
  /// The server returns all of them, including ones never touched and ones
  /// with no implementation, so the client renders a complete picture rather
  /// than an incomplete one.
  Future<List<PermissionItem>> listPermissions() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/permissions');
    final List<dynamic> rows = await _getList(uri);
    return rows
        .whereType<Map<String, dynamic>>()
        .map(PermissionItem.fromJson)
        .toList();
  }

  /// Grants, revokes or pauses one capability.
  ///
  /// Returns the server's view rather than the requested one: the server may
  /// refuse (409 for a capability with no implementation), and echoing the
  /// request back would show a toggle that did not actually move.
  Future<PermissionItem> setPermission(
    String capability,
    PermissionState state,
  ) async {
    final Uri uri =
        Uri.parse('${_config.apiBaseUrl}/v1/permissions/$capability');
    final Map<String, dynamic> body = await _sendObject(
      'PATCH',
      uri,
      <String, Object?>{'state': PermissionItem.stateToWire(state)},
      expected: 200,
    );
    return PermissionItem.fromJson(body);
  }

  /// Emergency stop: pauses every granted capability.
  Future<int> pauseAllPermissions() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/permissions/pause');
    final Map<String, dynamic> body =
        await _sendObject('POST', uri, const <String, Object?>{}, expected: 200);
    return body['affected'] as int? ?? 0;
  }

  /// Lifts a pause.
  Future<int> resumeAllPermissions() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/permissions/resume');
    final Map<String, dynamic> body =
        await _sendObject('POST', uri, const <String, Object?>{}, expected: 200);
    return body['affected'] as int? ?? 0;
  }


  /// Registers this device and ensures the caller's profile exists.
  ///
  /// Called once after sign-in. Without it a user can authenticate but has no
  /// profile row, so every RLS-scoped write fails on a foreign key —
  /// authenticated and unusable.
  Future<String> establishSession() async {
    final Uri uri = Uri.parse('${_config.apiBaseUrl}/v1/auth/session');
    final Map<String, dynamic> body = await _sendObject(
      'POST',
      uri,
      <String, Object?>{'platform': _platform()},
      expected: 200,
    );
    final Object? userId = body['user_id'];
    if (userId is! String) {
      throw const ApiUnavailableException(
        'Pulse API returned an unexpected session response.',
      );
    }
    return userId;
  }

  /// The platform string the server accepts.
  String _platform() {
    if (kIsWeb) {
      return 'web';
    }
    return switch (defaultTargetPlatform) {
      TargetPlatform.android => 'android',
      TargetPlatform.iOS => 'ios',
      TargetPlatform.windows => 'windows',
      TargetPlatform.macOS => 'macos',
      TargetPlatform.linux => 'linux',
      // The server rejects anything outside its list, so an unknown platform
      // must not be invented here.
      _ => 'linux',
    };
  }

  void dispose() => _httpClient.close();
}

/// Event kinds the conversation screen reacts to.
///
/// A deliberate subset of the server's contract: audio events belong to the
/// voice surface, and mapping them here would imply this screen handles them.
enum ConversationEventType {
  textDelta,
  permissionRequired,
  completed,
  error,

  /// The Brain asks the phone to do something (M12.2 / M12.3):
  /// [ConversationEvent.action] says what, [ConversationEvent.text] names the
  /// app or the person. Actions this build does not understand are ignored
  /// like any unknown event.
  deviceAction,
}

/// One decoded server-sent event.
class ConversationEvent {
  const ConversationEvent(
    this.type,
    this.text, {
    this.action,
    this.missingPermissions = const <String>[],
  });

  final ConversationEventType type;
  final String text;

  /// Only for [ConversationEventType.completed]: the Pulse capabilities the
  /// request needed and did not have. Empty for every ordinary completion.
  final List<String> missingPermissions;

  /// Only for [ConversationEventType.deviceAction].
  final DeviceActionRequest? action;

  /// Decodes an SSE frame, or returns null for events this screen ignores.
  ///
  /// Unknown event names are ignored rather than treated as errors: the server
  /// may add one, and a client that broke on the first unfamiliar frame would
  /// turn a compatible change into an outage.
  static ConversationEvent? decode(String eventName, String data) {
    final Object? decoded = jsonDecode(data);
    if (decoded is! Map<String, dynamic>) {
      return null;
    }

    switch (eventName) {
      case 'text_delta':
        final Object? text = decoded['text'];
        return text is String
            ? ConversationEvent(ConversationEventType.textDelta, text)
            : null;
      case 'response_completed':
        final Object? missing = decoded['missing_permissions'];
        return ConversationEvent(
          ConversationEventType.completed,
          '',
          missingPermissions: missing is List<Object?>
              ? <String>[
                  for (final Object? name in missing)
                    if (name is String) name,
                ]
              : const <String>[],
        );
      case 'device_action':
        final DeviceActionRequest? request =
            DeviceActionRequest.fromPayload(decoded);
        return request == null
            ? null
            : ConversationEvent(
                ConversationEventType.deviceAction,
                request.app ?? request.target,
                action: request,
              );
      case 'error':
        final Object? code = decoded['code'];
        final String message = decoded['message'] is String
            ? decoded['message'] as String
            : 'Something went wrong.';
        // A permission refusal is a question, not a failure, and the Orb shows
        // it differently.
        return code == 'PERMISSION_REQUIRED'
            ? ConversationEvent(
                ConversationEventType.permissionRequired,
                message,
              )
            : ConversationEvent(ConversationEventType.error, message);
      default:
        return null;
    }
  }
}

/// What the person reads when the server answers with an error status. The
/// number itself means nothing to them, and a server error is not a
/// connection problem, so the sentence says which side had the trouble.
String _statusMessage(int statusCode) {
  if (statusCode >= 500) {
    return 'Pulse had a problem on its side. Try again in a moment.';
  }
  return 'Pulse could not complete that. Try again in a moment.';
}
