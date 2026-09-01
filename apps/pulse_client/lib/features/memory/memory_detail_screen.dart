import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'memory_controller.dart';
import 'memory_models.dart';

/// One memory: edit it, see why Pulse holds it, and read how it changed.
///
/// The explainability surface required by TASK 21 and Smart Memory v0.3 §16.
/// A user who cannot ask *"why do you know that?"* is being asked to trust the
/// system on faith, which is the opposite of what Pulse is for.
class MemoryDetailScreen extends ConsumerStatefulWidget {
  const MemoryDetailScreen({required this.memory, super.key});

  final MemoryItem memory;

  @override
  ConsumerState<MemoryDetailScreen> createState() => _MemoryDetailScreenState();
}

class _MemoryDetailScreenState extends ConsumerState<MemoryDetailScreen> {
  late final TextEditingController _title =
      TextEditingController(text: widget.memory.title ?? '');
  late final TextEditingController _summary =
      TextEditingController(text: widget.memory.summary ?? '');
  bool _saving = false;

  @override
  void dispose() {
    _title.dispose();
    _summary.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    if (_title.text.trim().isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('A memory needs a title.')),
      );
      return;
    }

    setState(() => _saving = true);
    await ref.read(memoryCenterControllerProvider.notifier).edit(
          widget.memory.id,
          title: _title.text.trim(),
          summary: _summary.text.trim(),
        );
    if (!mounted) {
      return;
    }
    setState(() => _saving = false);

    // Refreshed rather than assumed: an edit appends a revision, and the
    // explanation shown must reflect the edit that just happened.
    ref.invalidate(memoryExplanationProvider(widget.memory.id));
    ref.invalidate(memoryRevisionsProvider(widget.memory.id));

    final MemoryCenterState state = ref.read(memoryCenterControllerProvider);
    if (state.errorMessage == null && mounted) {
      Navigator.of(context).pop();
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Memory')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: <Widget>[
          TextField(
            controller: _title,
            decoration: const InputDecoration(
              labelText: 'What Pulse remembers',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _summary,
            minLines: 2,
            maxLines: 6,
            decoration: const InputDecoration(
              labelText: 'Details (optional)',
              border: OutlineInputBorder(),
            ),
          ),
          const SizedBox(height: 16),
          FilledButton(
            onPressed: _saving ? null : _save,
            child: Text(_saving ? 'Saving…' : 'Save changes'),
          ),
          const SizedBox(height: 24),
          _WhySection(memoryId: widget.memory.id),
          const SizedBox(height: 24),
          _HistorySection(memoryId: widget.memory.id),
        ],
      ),
    );
  }
}

class _WhySection extends ConsumerWidget {
  const _WhySection({required this.memoryId});

  final String memoryId;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final AsyncValue<MemoryExplanation> explanation =
        ref.watch(memoryExplanationProvider(memoryId));

    return Semantics(
      container: true,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(
            'Why Pulse knows this',
            style: Theme.of(context).textTheme.titleMedium,
          ),
          const SizedBox(height: 8),
          explanation.when(
            loading: () => const LinearProgressIndicator(),
            // A failed explanation says so. Showing nothing would look like
            // "there is no reason", which is a different and worse claim.
            error: (Object _, StackTrace __) =>
                const Text("Couldn't load the explanation just now."),
            data: (MemoryExplanation value) => Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(value.reason),
                const SizedBox(height: 8),
                Text(
                  <String>[
                    value.confirmationState == 'CONFIRMED'
                        ? 'You confirmed this'
                        : 'Not confirmed yet',
                    '${value.revisionCount} version(s)',
                    value.isIndexed
                        ? 'Searchable by meaning'
                        : 'Not yet searchable by meaning',
                  ].join(' · '),
                  style: Theme.of(context).textTheme.bodySmall,
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _HistorySection extends ConsumerWidget {
  const _HistorySection({required this.memoryId});

  final String memoryId;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final AsyncValue<List<MemoryRevision>> revisions =
        ref.watch(memoryRevisionsProvider(memoryId));

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Text('How it changed', style: Theme.of(context).textTheme.titleMedium),
        const SizedBox(height: 8),
        revisions.when(
          loading: () => const LinearProgressIndicator(),
          error: (Object _, StackTrace __) =>
              const Text("Couldn't load the history just now."),
          data: (List<MemoryRevision> items) => Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              for (final MemoryRevision revision in items)
                Padding(
                  padding: const EdgeInsets.only(bottom: 6),
                  child: Text(
                    'v${revision.revision} · '
                    '${revision.changedBy.toLowerCase()} · '
                    '${revision.title ?? "(no title)"}',
                    style: Theme.of(context).textTheme.bodySmall,
                  ),
                ),
            ],
          ),
        ),
      ],
    );
  }
}
