/// The person's own clock, as the server wants to hear it.
///
/// The server cannot know what "tomorrow at three" means without the date and
/// the UTC offset where the person is, so every turn carries them. The format
/// is ISO 8601 with the offset written out -- `2026-11-22T17:43:05+01:00` --
/// because a time without an offset is refused on the other end.
String localTimeStamp(DateTime moment) {
  final DateTime local = moment.toLocal();
  final Duration offset = local.timeZoneOffset;
  final int offsetMinutes = offset.inMinutes.abs();
  return '${_digits(local.year, 4)}-${_digits(local.month, 2)}-'
      '${_digits(local.day, 2)}T${_digits(local.hour, 2)}:'
      '${_digits(local.minute, 2)}:${_digits(local.second, 2)}'
      '${offset.isNegative ? '-' : '+'}'
      '${_digits(offsetMinutes ~/ 60, 2)}:${_digits(offsetMinutes % 60, 2)}';
}

/// [url] with the person's local time added as the `local_time` query
/// parameter, for the voice WebSocket.
///
/// Building the query through [Uri.replace] percent-encodes the `+` of a
/// positive offset; written into the string by hand, the server would read it
/// as a space.
Uri withLocalTime(Uri url, DateTime moment) => url.replace(
      queryParameters: <String, String>{
        ...url.queryParameters,
        'local_time': localTimeStamp(moment),
      },
    );

String _digits(int value, int width) => value.toString().padLeft(width, '0');
