import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'memory_controller.dart';
import 'memory_detail_screen.dart';
import 'memory_models.dart';

/// The Memory Center.
///
/// Acceptance for TASK 21: a user can **fully manage** stored memories — see
/// them, search them, edit them, delete them individually or all at once, and
/// ask why each one exists.
///
/// The screen distinguishes four situations that all show zero rows, because
/// they mean entirely different things: loading, memory switched off, a search
/// with no matches, and genuinely having no memories.
class MemoryCenterScreen extends ConsumerStatefulWidget {
  const MemoryCenterScreen({super.key});

  @override
  ConsumerState<MemoryCenterScreen> createState() => _MemoryCenterScreenState();
}

class _MemoryCenterScreenState extends ConsumerState<MemoryCenterScreen> {
  final TextEditingController _search = TextEditingController();

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback(
      (_) => ref.read(memoryCenterControllerProvider.notifier).load(),
    );
  }

  @override
  void dispose() {
    _search.dispose();
    super.dispose();
  }

  Future<void> _confirmDeleteAll() async {
    final int? count = await showDialog<int>(
      context: context,
      builder: (BuildContext context) => AlertDialog(
        title: const Text('Delete every memory?'),
        // Says plainly what is lost. Deletion purges the content server-side;
        // a vague "are you sure?" would not tell the user that.
        content: const Text(
          'This permanently removes everything Pulse remembers about you, '
          'including the history of how each memory changed. It cannot be '
          'undone.',
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(context).pop(),
            child: const Text('Keep them'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(1),
            child: const Text('Delete everything'),
          ),
        ],
      ),
    );

    if (count == null || !mounted) {
      return;
    }
    final int deleted =
        await ref.read(memoryCenterControllerProvider.notifier).deleteAll();
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Deleted $deleted memories.')),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final MemoryCenterState state = ref.watch(memoryCenterControllerProvider);

    return Scaffold(
      appBar: AppBar(
        title: const Text('What Pulse remembers'),
        actions: <Widget>[
          if (state.phase == MemoryPhase.ready && state.items.isNotEmpty)
            IconButton(
              tooltip: 'Delete every memory',
              onPressed: _confirmDeleteAll,
              icon: const Icon(Icons.delete_sweep_outlined),
            ),
        ],
      ),
      body: Column(
        children: <Widget>[
          Padding(
            padding: const EdgeInsets.all(16),
            child: TextField(
              controller: _search,
              enabled: state.phase != MemoryPhase.disabled,
              textInputAction: TextInputAction.search,
              onSubmitted: (String value) => ref
                  .read(memoryCenterControllerProvider.notifier)
                  .search(value),
              decoration: InputDecoration(
                hintText: 'Search your memories',
                prefixIcon: const Icon(Icons.search),
                border: const OutlineInputBorder(),
                suffixIcon: state.isSearching
                    ? IconButton(
                        tooltip: 'Clear search',
                        icon: const Icon(Icons.close),
                        onPressed: () {
                          _search.clear();
                          ref
                              .read(memoryCenterControllerProvider.notifier)
                              .load();
                        },
                      )
                    : null,
              ),
            ),
          ),
          if (state.errorMessage != null)
            _ErrorBanner(
              message: state.errorMessage!,
              onDismiss: () => ref
                  .read(memoryCenterControllerProvider.notifier)
                  .clearError(),
            ),
          Expanded(child: _Body(state: state)),
        ],
      ),
    );
  }
}

class _Body extends StatelessWidget {
  const _Body({required this.state});

  final MemoryCenterState state;

  @override
  Widget build(BuildContext context) {
    switch (state.phase) {
      case MemoryPhase.loading:
        return Center(
          child: Semantics(
            label: 'Loading your memories',
            liveRegion: true,
            child: const CircularProgressIndicator(),
          ),
        );

      case MemoryPhase.disabled:
        // The distinction that matters most on this screen.
        return const _Message(
          icon: Icons.visibility_off_outlined,
          title: 'Long-term memory is switched off',
          body: 'Pulse is not reading or storing memories right now. Anything '
              'saved earlier is still there and will reappear when you turn '
              'memory back on.',
        );

      case MemoryPhase.failed:
        return const _Message(
          icon: Icons.cloud_off_outlined,
          title: "Couldn't load your memories",
          body: 'Pulse could not load them right now. Nothing was lost, so try '
              'again in a moment.',
        );

      case MemoryPhase.ready:
        if (state.items.isEmpty) {
          return state.isSearching
              ? const _Message(
                  icon: Icons.search_off_outlined,
                  title: 'No memories match that',
                  body: 'Try different words, or clear the search to see '
                      'everything.',
                )
              : const _Message(
                  icon: Icons.psychology_outlined,
                  title: 'Pulse has not saved anything yet',
                  body: 'Ask Pulse to remember something and it will appear '
                      'here.',
                );
        }
        return _MemoryList(items: state.items);
    }
  }
}

class _MemoryList extends ConsumerWidget {
  const _MemoryList({required this.items});

  final List<MemoryItem> items;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return ListView.separated(
      padding: const EdgeInsets.symmetric(horizontal: 16),
      itemCount: items.length,
      separatorBuilder: (_, __) => const Divider(height: 1),
      itemBuilder: (BuildContext context, int index) {
        final MemoryItem item = items[index];

        return Dismissible(
          key: ValueKey<String>(item.id),
          direction: DismissDirection.endToStart,
          // Confirmed before it happens: deletion purges content server-side
          // and an accidental swipe must not destroy something.
          confirmDismiss: (_) => _confirmDelete(context, item),
          onDismissed: (_) =>
              ref.read(memoryCenterControllerProvider.notifier).delete(item.id),
          background: Container(
            alignment: Alignment.centerRight,
            padding: const EdgeInsets.only(right: 20),
            color: Theme.of(context).colorScheme.errorContainer,
            child: const Icon(Icons.delete_outline),
          ),
          child: ListTile(
            title: Text(item.displayTitle),
            subtitle: Text(
              <String>[
                item.category,
                if (item.wasProposedByPulse) 'noticed by Pulse',
                item.searchabilityLabel,
              ].join(' · '),
            ),
            trailing: const Icon(Icons.chevron_right),
            onTap: () => Navigator.of(context).push(
              MaterialPageRoute<void>(
                builder: (_) => MemoryDetailScreen(memory: item),
              ),
            ),
          ),
        );
      },
    );
  }

  Future<bool> _confirmDelete(BuildContext context, MemoryItem item) async {
    final bool? confirmed = await showDialog<bool>(
      context: context,
      builder: (BuildContext context) => AlertDialog(
        title: const Text('Delete this memory?'),
        content: Text(
          'Pulse will permanently forget "${item.displayTitle}". '
          'This cannot be undone.',
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('Keep it'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text('Delete'),
          ),
        ],
      ),
    );
    return confirmed ?? false;
  }
}

class _Message extends StatelessWidget {
  const _Message({required this.icon, required this.title, required this.body});

  final IconData icon;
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
              Icon(icon, size: 40),
              const SizedBox(height: 16),
              Text(title, style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: 8),
              Text(
                body,
                textAlign: TextAlign.center,
                style: Theme.of(context).textTheme.bodyMedium,
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _ErrorBanner extends StatelessWidget {
  const _ErrorBanner({required this.message, required this.onDismiss});

  final String message;
  final VoidCallback onDismiss;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      liveRegion: true,
      container: true,
      child: Container(
        width: double.infinity,
        margin: const EdgeInsets.symmetric(horizontal: 16),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: Theme.of(context).colorScheme.surfaceContainerHighest,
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
