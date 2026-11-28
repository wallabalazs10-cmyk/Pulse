import 'dart:convert';

import 'package:http/http.dart' as http;

import '../errors/app_exception.dart';

/// The code the server puts in the body of a 503 while the beta is paused.
const String betaPausedCode = 'SERVICE_PAUSED';

/// Wraps an HTTP client so a paused beta is recognised in one place.
///
/// While the server's stop switch is on, every call answers 503 with
/// `{"error": "SERVICE_PAUSED"}`. Without this each of the many call sites would
/// show "status 503" instead. Here the answer becomes a [BetaPausedException]
/// carrying a sentence for the person, and every other response, 503 included,
/// passes through untouched.
class BetaPauseAwareClient extends http.BaseClient {
  BetaPauseAwareClient(this._inner);

  final http.Client _inner;

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    final http.StreamedResponse response = await _inner.send(request);
    if (response.statusCode != 503) {
      return response;
    }

    // A 503 is rare and small, so reading it whole is cheap. It is then handed
    // on again, so an ordinary 503 still reaches its caller as it was.
    final List<int> bytes = await response.stream.toBytes();
    if (_isBetaPaused(bytes)) {
      throw const BetaPausedException();
    }
    return http.StreamedResponse(
      Stream<List<int>>.value(bytes),
      response.statusCode,
      contentLength: bytes.length,
      request: response.request,
      headers: response.headers,
      isRedirect: response.isRedirect,
      persistentConnection: response.persistentConnection,
      reasonPhrase: response.reasonPhrase,
    );
  }

  @override
  void close() => _inner.close();
}

bool _isBetaPaused(List<int> body) {
  try {
    final Object? decoded = jsonDecode(utf8.decode(body));
    return decoded is Map<String, dynamic> && decoded['error'] == betaPausedCode;
  } catch (_) {
    // Not JSON, so not ours.
    return false;
  }
}
