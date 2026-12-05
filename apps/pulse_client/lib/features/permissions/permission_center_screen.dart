import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'permission_controller.dart';
import 'permission_models.dart';

/// The Permission Center.
///
/// Product Specification v0.1 §6: every permission explains what Pulse does
/// with it. The explanation comes from the server, so one wording lives in one
/// place and the screen cannot drift from what the backend actually enforces.
///
/// Capabilities with no implementation are **shown and flagged** rather than
/// hidden. A settings screen that quietly omits things is less honest than one
/// that says plainly a toggle does nothing yet.
class PermissionCenterScreen extends ConsumerStatefulWidget {
  const PermissionCenterScreen({super.key});

  @override
  ConsumerState<PermissionCenterScreen> createState() =>
      _PermissionCenterScreenState();
}

class _PermissionCenterScreenState
    extends ConsumerState<PermissionCenterScreen> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback(
      (_) => ref.read(permissionCenterControllerProvider.notifier).load(),
    );
  }

  Future<void> _confirmPauseAll() async {
    final bool? confirmed = await showDialog<bool>(
      context: context,
      builder: (BuildContext context) => AlertDialog(
        title: const Text('Pause everything?'),
        content: const Text(
          'Pulse will stop using every permission you have granted. Nothing is '
          'deleted, and you can resume at any time.',
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('Cancel'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text('Pause everything'),
          ),
        ],
      ),
    );

    if (confirmed ?? false) {
      await ref.read(permissionCenterControllerProvider.notifier).pauseAll();
    }
  }

  @override
  Widget build(BuildContext context) {
    final PermissionCenterState state =
        ref.watch(permissionCenterControllerProvider);
    final PermissionCenterController controller =
        ref.read(permissionCenterControllerProvider.notifier);

    return Scaffold(
      appBar: AppBar(title: const Text('What Pulse may do')),
      body: Column(
        children: <Widget>[
          if (state.notice != null)
            _Banner(
              message: state.notice!,
              tone: _BannerTone.information,
              onDismiss: controller.clearMessages,
            ),
          if (state.errorMessage != null)
            _Banner(
              message: state.errorMessage!,
              tone: _BannerTone.problem,
              onDismiss: controller.clearMessages,
            ),
          Expanded(
            child: switch (state.phase) {
              PermissionPhase.loading => Center(
                  child: Semantics(
                    label: 'Loading your permissions',
                    liveRegion: true,
                    child: const CircularProgressIndicator(),
                  ),
                ),
              PermissionPhase.failed => const _Message(
                  title: "Couldn't load your permissions",
                  body: 'Pulse could not load them right now. Nothing has changed, so '
                      'try again in a moment.',
                ),
              PermissionPhase.ready => _PermissionList(state: state),
            },
          ),
          if (state.phase == PermissionPhase.ready)
            _EmergencyControls(
              state: state,
              onPause: _confirmPauseAll,
              onResume: controller.resumeAll,
            ),
        ],
      ),
    );
  }
}

class _PermissionList extends ConsumerWidget {
  const _PermissionList({required this.state});

  final PermissionCenterState state;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final PermissionCenterController controller =
        ref.read(permissionCenterControllerProvider.notifier);

    return ListView.separated(
      padding: const EdgeInsets.symmetric(horizontal: 8),
      itemCount: state.items.length,
      separatorBuilder: (_, __) => const Divider(height: 1),
      itemBuilder: (BuildContext context, int index) {
        final PermissionItem item = state.items[index];

        return Semantics(
          // Announced together: a screen-reader user needs the state and the
          // reason in one breath, not as two unrelated fragments.
          label: '${item.displayName}. ${item.stateLabel}. ${item.purpose}',
          child: ExcludeSemantics(
            child: SwitchListTile(
              value: item.isActive,
              // Disabled rather than hidden: the user can see the capability
              // exists and that Pulse cannot do it yet.
              onChanged: item.available
                  ? (bool wanted) => controller.set(
                        item.capability,
                        wanted ? PermissionState.always : PermissionState.denied,
                      )
                  : null,
              title: Text(item.displayName),
              subtitle: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Text(item.purpose),
                  const SizedBox(height: 4),
                  Text(
                    item.stateLabel,
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ],
              ),
              isThreeLine: true,
            ),
          ),
        );
      },
    );
  }
}

class _EmergencyControls extends StatelessWidget {
  const _EmergencyControls({
    required this.state,
    required this.onPause,
    required this.onResume,
  });

  final PermissionCenterState state;
  final VoidCallback onPause;
  final VoidCallback onResume;

  @override
  Widget build(BuildContext context) {
    // Offered only when there is something to act on: a control that does
    // nothing teaches people that controls do nothing.
    if (!state.hasActivePermissions && !state.hasPausedPermissions) {
      return const SizedBox.shrink();
    }

    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Row(
          children: <Widget>[
            if (state.hasActivePermissions)
              Expanded(
                child: OutlinedButton.icon(
                  onPressed: onPause,
                  icon: const Icon(Icons.pause_circle_outline),
                  label: const Text('Pause everything'),
                ),
              ),
            if (state.hasActivePermissions && state.hasPausedPermissions)
              const SizedBox(width: 12),
            if (state.hasPausedPermissions)
              Expanded(
                child: FilledButton.icon(
                  onPressed: onResume,
                  icon: const Icon(Icons.play_circle_outline),
                  label: const Text('Resume'),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class _Message extends StatelessWidget {
  const _Message({required this.title, required this.body});

  final String title;
  final String body;

  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 32),
        child: Semantics(
          liveRegion: true,
          container: true,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              Text(title, style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: 8),
              Text(body, textAlign: TextAlign.center),
            ],
          ),
        ),
      ),
    );
  }
}

enum _BannerTone { information, problem }

class _Banner extends StatelessWidget {
  const _Banner({
    required this.message,
    required this.tone,
    required this.onDismiss,
  });

  final String message;
  final _BannerTone tone;
  final VoidCallback onDismiss;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      liveRegion: true,
      container: true,
      child: Container(
        width: double.infinity,
        margin: const EdgeInsets.fromLTRB(16, 8, 16, 0),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: tone == _BannerTone.information
              ? Theme.of(context).colorScheme.secondaryContainer
              : Theme.of(context).colorScheme.surfaceContainerHighest,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Row(
          children: <Widget>[
            Expanded(child: Text(message)),
            TextButton(onPressed: onDismiss, child: const Text('Dismiss')),
          ],
        ),
      ),
    );
  }
}
