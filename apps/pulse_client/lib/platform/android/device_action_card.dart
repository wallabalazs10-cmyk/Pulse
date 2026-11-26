import 'package:flutter/material.dart';

import 'device_action_flow.dart';
import 'device_actions.dart';

/// Puts a call or message to the person before the phone does anything.
///
/// Plain on purpose: who, what, two buttons. When a name matched several
/// contacts the card lists them instead, and tapping one is the confirmation.
class DeviceActionCard extends StatelessWidget {
  const DeviceActionCard({
    required this.pending,
    required this.onConfirm,
    required this.onCancel,
    this.onPlace,
    this.onReadCalendar,
    this.allowAlways = true,
    this.now,
    super.key,
  });

  final PendingDeviceAction pending;
  final void Function(ContactMatch? choice) onConfirm;
  final VoidCallback onCancel;

  /// A reminder's answer: where the person wants it. Without it a reminder
  /// card has no way to be answered, so the screens always pass it.
  final void Function(ReminderDestination destination)? onPlace;

  /// A calendar question's answer: look this once, or always. Without it the
  /// card could only say no, so the screens always pass it.
  final void Function({required bool always})? onReadCalendar;

  /// Whether the calendar card offers "Always allow". The voice session cannot
  /// save that choice, so it offers only "Allow once" and "No".
  final bool allowAlways;

  /// The person's own clock, for deciding whether the clock buttons apply.
  final DateTime Function()? now;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final DeviceActionRequest request = pending.request;
    if (request.kind == DeviceActionKind.createReminder) {
      return _reminder(context, colors, request);
    }
    if (request.kind == DeviceActionKind.readCalendar) {
      return _calendarRead(context, colors, request);
    }
    final bool isCall = request.kind == DeviceActionKind.call;
    final String title = isCall
        ? 'Call ${request.target}?'
        : 'Send a message to ${request.target}?';

    return Container(
      key: const Key('device-action-card'),
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: colors.secondaryContainer,
        borderRadius: BorderRadius.circular(16),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          Text(title, style: Theme.of(context).textTheme.titleMedium),
          if (request.text != null) ...<Widget>[
            const SizedBox(height: 8),
            Text('"${request.text}"'),
          ],
          if (pending.matches.isNotEmpty) ...<Widget>[
            const SizedBox(height: 8),
            const Text('Which one?'),
            for (final ContactMatch match in pending.matches)
              TextButton(
                key: Key('device-action-choice-${match.number}'),
                onPressed: () => onConfirm(match),
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: Text('${match.name} · ${match.number}'),
                ),
              ),
          ],
          const SizedBox(height: 8),
          Row(
            mainAxisAlignment: MainAxisAlignment.end,
            children: <Widget>[
              TextButton(
                key: const Key('device-action-cancel'),
                onPressed: onCancel,
                child: const Text('Cancel'),
              ),
              if (pending.matches.isEmpty)
                FilledButton(
                  key: const Key('device-action-confirm'),
                  onPressed: () => onConfirm(null),
                  child: Text(isCall ? 'Call' : 'Send'),
                ),
            ],
          ),
        ],
      ),
    );
  }

  /// A reminder is a question: where should it go? The timer and alarm buttons
  /// appear only when the moment is within a day, as the clock app cannot hold
  /// a date.
  Widget _reminder(
    BuildContext context,
    ColorScheme colors,
    DeviceActionRequest request,
  ) {
    final DateTime start = request.start ?? DateTime.now();
    final bool clockFits =
        DeviceActionFlow.reachesClock(start, (now ?? DateTime.now)());
    return Container(
      key: const Key('device-action-card'),
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: colors.secondaryContainer,
        borderRadius: BorderRadius.circular(16),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          Text(
            'Where should I put "${request.title}"?',
            key: const Key('device-action-reminder-title'),
            style: Theme.of(context).textTheme.titleMedium,
          ),
          const SizedBox(height: 8),
          Text(_moment(start), key: const Key('device-action-reminder-when')),
          const SizedBox(height: 8),
          Wrap(
            alignment: WrapAlignment.end,
            spacing: 8,
            children: <Widget>[
              TextButton(
                key: const Key('device-action-cancel'),
                onPressed: onCancel,
                child: const Text('Cancel'),
              ),
              if (clockFits)
                OutlinedButton(
                  key: const Key('device-action-place-timer'),
                  onPressed: () => onPlace?.call(ReminderDestination.timer),
                  child: const Text('Timer'),
                ),
              if (clockFits)
                OutlinedButton(
                  key: const Key('device-action-place-alarm'),
                  onPressed: () => onPlace?.call(ReminderDestination.alarm),
                  child: const Text('Alarm'),
                ),
              OutlinedButton(
                key: const Key('device-action-place-pulse'),
                onPressed: () => onPlace?.call(ReminderDestination.pulse),
                child: const Text('Pulse'),
              ),
              FilledButton(
                key: const Key('device-action-place-calendar'),
                onPressed: () => onPlace?.call(ReminderDestination.calendar),
                child: const Text('Calendar'),
              ),
            ],
          ),
        ],
      ),
    );
  }

  /// A question about the schedule: may Pulse look at the calendar for these
  /// days? Says plainly where the entries go, because that is the whole of what
  /// the person is agreeing to.
  Widget _calendarRead(
    BuildContext context,
    ColorScheme colors,
    DeviceActionRequest request,
  ) {
    final DateTime? first = request.fromDate;
    final DateTime? last = request.toDate;
    final String days = first == null || last == null
        ? ''
        : (first == last
            ? _day(first)
            : '${_day(first)} to ${_day(last)}');
    return Container(
      key: const Key('device-action-card'),
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: colors.secondaryContainer,
        borderRadius: BorderRadius.circular(16),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          Text(
            'Look at your calendar?',
            key: const Key('device-action-calendar-title'),
            style: Theme.of(context).textTheme.titleMedium,
          ),
          const SizedBox(height: 8),
          Text(days, key: const Key('device-action-calendar-days')),
          const SizedBox(height: 8),
          const Text(
            'The titles, times and places for these days go to Pulse\'s AI '
            'model for this one answer. They are not stored.',
            key: Key('device-action-calendar-note'),
          ),
          const SizedBox(height: 8),
          Wrap(
            alignment: WrapAlignment.end,
            spacing: 8,
            children: <Widget>[
              TextButton(
                key: const Key('device-action-cancel'),
                onPressed: onCancel,
                child: const Text('No'),
              ),
              if (allowAlways)
                OutlinedButton(
                  key: const Key('device-action-calendar-always'),
                  onPressed: () => onReadCalendar?.call(always: true),
                  child: const Text('Always allow'),
                ),
              FilledButton(
                key: const Key('device-action-calendar-once'),
                onPressed: () => onReadCalendar?.call(always: false),
                child: const Text('Allow once'),
              ),
            ],
          ),
        ],
      ),
    );
  }

  static String _day(DateTime day) {
    String two(int n) => n.toString().padLeft(2, '0');
    return '${day.year}-${two(day.month)}-${two(day.day)}';
  }

  static String _moment(DateTime start) {
    String two(int n) => n.toString().padLeft(2, '0');
    return '${start.year}-${two(start.month)}-${two(start.day)} '
        '${two(start.hour)}:${two(start.minute)}';
  }
}
