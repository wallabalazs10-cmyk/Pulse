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
    super.key,
  });

  final PendingDeviceAction pending;
  final void Function(ContactMatch? choice) onConfirm;
  final VoidCallback onCancel;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    final DeviceActionRequest request = pending.request;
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
}
