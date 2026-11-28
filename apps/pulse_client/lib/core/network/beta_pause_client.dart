import 'dart:convert';

import 'package:http/http.dart' as http;

import '../errors/app_exception.dart';

/// The code the server puts in the body of a 503 while the beta is paused.
const String betaPausedCode = 'SERVICE_PAUSED';

/// The code of a 429 when the day's allowance is used up. It arrives inside
/// `detail`, the way every other refusal from a route does.
const String dailyLimitCode = 'DAILY_LIMIT_REACHED';

/// The code of a 429 from the request rate limiter. It arrives at the top level.
const String rateLimitedCode = 'RATE_LIMITED';

/// Wraps an HTTP client so the server's refusals that explain themselves are
/// recognised in one place.
///
/// Three answers are turned into an exception carrying a sentence for the
/// person: a 503 while the beta is paused ([BetaPausedException]), a 429 when
/// the day's allowance is used up ([DailyLimitException]) and a 429 from the
/// rate limiter ([RateLimitedException]). Without this each of the many call
/// sites would show "status 503" or "status 429". Every other response, a 503
/// or 429 with another body included, passes through untouched.
class BetaPauseAwareClient extends http.BaseClient {
  BetaPauseAwareClient(this._inner);

  final http.Client _inner;

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    final http.StreamedResponse response = await _inner.send(request);
    if (response.statusCode != 503 && response.statusCode != 429) {
      return response;
    }

    // These answers are rare and small, so reading them whole is cheap. The
    // body is then handed on again, so an ordinary one still reaches its caller
    // as it was.
    final List<int> bytes = await response.stream.toBytes();
    final AppException? refusal = _explain(response.statusCode, bytes);
    if (refusal != null) {
      throw refusal;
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

Object? _decode(List<int> body) {
  try {
    return jsonDecode(utf8.decode(body));
  } catch (_) {
    // Not JSON, so not ours.
    return null;
  }
}

AppException? _explain(int statusCode, List<int> body) {
  final Object? decoded = _decode(body);
  if (decoded is! Map<String, dynamic>) {
    return null;
  }

  if (statusCode == 503) {
    return decoded['error'] == betaPausedCode ? const BetaPausedException() : null;
  }

  // 429
  if (decoded['error'] == rateLimitedCode) {
    return const RateLimitedException();
  }
  final Object? detail = decoded['detail'];
  if (detail is Map<String, dynamic> && detail['error'] == dailyLimitCode) {
    return const DailyLimitException();
  }
  return null;
}
