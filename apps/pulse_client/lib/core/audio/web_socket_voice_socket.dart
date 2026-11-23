import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:web_socket_channel/io.dart';
import 'package:web_socket_channel/status.dart' as status;
import 'package:web_socket_channel/web_socket_channel.dart';

import '../time/local_time.dart';
import 'voice_audio.dart';

/// The voice WebSocket, backed by `web_socket_channel`.
///
/// The token travels in the `Authorization` header, not the query string. The
/// server checks the header first and only falls back to `access_token` for
/// browsers, which cannot set headers on a handshake -- this client can, and a
/// credential in a URL is a credential in an access log.
///
/// The person's local time and UTC offset ride in the `local_time` query
/// parameter, so a spoken "tomorrow at three" means the person's tomorrow.
/// It is added here, where the connection is made, so every voice surface
/// sends it without each controller having to remember.
class WebSocketVoiceSocket implements VoiceSocket {
  WebSocketVoiceSocket({DateTime Function()? now}) : _now = now ?? DateTime.now;

  final DateTime Function() _now;
  WebSocketChannel? _channel;

  @override
  Future<void> connect({required Uri url, required String accessToken}) async {
    final WebSocket socket = await WebSocket.connect(
      withLocalTime(url, _now()).toString(),
      headers: <String, Object>{
        HttpHeaders.authorizationHeader: 'Bearer $accessToken',
      },
    );
    _channel = IOWebSocketChannel(socket);
  }

  @override
  Stream<Object> get frames {
    final WebSocketChannel? channel = _channel;
    if (channel == null) {
      return const Stream<Object>.empty();
    }
    return channel.stream.map<Object>(_normalise);
  }

  /// Bytes arrive as `List<int>` on some platforms and `Uint8List` on others.
  /// The controller distinguishes audio from events by type, so the type has
  /// to be settled here rather than guessed there.
  Object _normalise(Object? frame) {
    if (frame is Uint8List) {
      return frame;
    }
    if (frame is List<int>) {
      return Uint8List.fromList(frame);
    }
    return frame ?? '';
  }

  @override
  void sendAudio(Uint8List frame) {
    if (frame.length > VoiceAudioFormat.maxFrameBytes) {
      // The server refuses an oversized frame and closes the turn. Splitting
      // here keeps a large capture buffer from ending a working session.
      for (int start = 0;
          start < frame.length;
          start += VoiceAudioFormat.maxFrameBytes) {
        final int end =
            (start + VoiceAudioFormat.maxFrameBytes).clamp(0, frame.length);
        _channel?.sink.add(Uint8List.sublistView(frame, start, end));
      }
      return;
    }
    _channel?.sink.add(frame);
  }

  @override
  void sendControl(Map<String, Object?> message) {
    _channel?.sink.add(jsonEncode(message));
  }

  @override
  Future<void> close() async {
    final WebSocketChannel? channel = _channel;
    _channel = null;
    await channel?.sink.close(status.normalClosure);
  }
}
