import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/files/document_picker.dart';
import 'document_controller.dart';
import 'document_models.dart';

/// What the person decided in the question dialog.
class _Choice {
  const _Choice({required this.question, required this.remember});

  final String question;
  final bool remember;
}

/// Documents: ask about a file, or have Pulse remember it.
///
/// Two separate things on one screen, kept visibly apart. "Answer once" reads
/// the file for this question and keeps nothing. "Remember" stores what Pulse
/// read, so it can be asked about later, and can be forgotten from the list.
class DocumentsScreen extends ConsumerStatefulWidget {
  const DocumentsScreen({super.key});

  @override
  ConsumerState<DocumentsScreen> createState() => _DocumentsScreenState();
}

class _DocumentsScreenState extends ConsumerState<DocumentsScreen> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) {
        unawaited(ref.read(documentsControllerProvider.notifier).load());
      }
    });
  }

  Future<void> _chooseFile() async {
    final DocumentsController controller =
        ref.read(documentsControllerProvider.notifier);
    final PickedDocument? file = await controller.pickFile();
    if (file == null || !mounted) {
      return;
    }

    final bool canRemember =
        ref.read(documentsControllerProvider).phase != DocumentsPhase.disabled;
    final _Choice? choice = await showDialog<_Choice>(
      context: context,
      builder: (BuildContext context) => _QuestionDialog(
        title: file.name,
        canRemember: canRemember,
      ),
    );
    if (choice == null) {
      return;
    }
    if (choice.remember) {
      await controller.remember(file);
    } else {
      await controller.askOnce(file, choice.question);
    }
  }

  Future<void> _askAbout(DocumentItem item) async {
    final _Choice? choice = await showDialog<_Choice>(
      context: context,
      builder: (BuildContext context) =>
          _QuestionDialog(title: item.displayTitle, askingRemembered: true),
    );
    if (choice == null || !mounted) {
      return;
    }
    await ref
        .read(documentsControllerProvider.notifier)
        .askAbout(item, choice.question);
  }

  Future<void> _confirmForget(DocumentItem item) async {
    final bool? forget = await showDialog<bool>(
      context: context,
      builder: (BuildContext context) => AlertDialog(
        title: const Text('Forget this document?'),
        content: Text(
          'Pulse will delete "${item.displayTitle}" and everything it read '
          'from it. This cannot be undone.',
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('Keep it'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text('Forget it'),
          ),
        ],
      ),
    );
    if (forget != true || !mounted) {
      return;
    }
    await ref.read(documentsControllerProvider.notifier).delete(item);
  }

  @override
  Widget build(BuildContext context) {
    final DocumentsState state = ref.watch(documentsControllerProvider);
    final DocumentsController controller =
        ref.read(documentsControllerProvider.notifier);

    return Scaffold(
      appBar: AppBar(title: const Text('Documents')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: <Widget>[
          Text(
            'Ask about a PDF, a Word file or a picture of a page. Pulse can '
            'answer once and forget it, or remember it for later.',
            style: Theme.of(context).textTheme.bodyMedium,
          ),
          const SizedBox(height: 16),
          FilledButton.icon(
            key: const Key('choose-file'),
            onPressed: state.isBusy ? null : _chooseFile,
            icon: const Icon(Icons.attach_file),
            label: const Text('Choose a file'),
          ),
          if (state.isBusy) ...<Widget>[
            const SizedBox(height: 16),
            _WorkStatus(work: state.work),
          ],
          if (state.errorMessage != null &&
              state.phase != DocumentsPhase.failed) ...<Widget>[
            const SizedBox(height: 16),
            _ErrorBanner(
              text: state.errorMessage!,
              onDismiss: controller.clearError,
            ),
          ],
          if (state.hasAnswer) ...<Widget>[
            const SizedBox(height: 16),
            _AnswerCard(
              about: state.answeredAbout,
              text: state.answer,
              onClose: state.isBusy ? null : controller.clearAnswer,
            ),
          ],
          const SizedBox(height: 24),
          Text(
            'Remembered documents',
            style: Theme.of(context).textTheme.titleMedium,
          ),
          const SizedBox(height: 8),
          _Remembered(
            state: state,
            onRetry: controller.load,
            onAsk: _askAbout,
            onForget: _confirmForget,
          ),
        ],
      ),
    );
  }
}

class _WorkStatus extends StatelessWidget {
  const _WorkStatus({required this.work});

  final DocumentsWork work;

  @override
  Widget build(BuildContext context) {
    final String label =
        work == DocumentsWork.sending ? 'Sending and reading…' : 'Answering…';
    return Semantics(
      liveRegion: true,
      label: label,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          const LinearProgressIndicator(),
          const SizedBox(height: 8),
          Text(label, style: Theme.of(context).textTheme.bodyMedium),
        ],
      ),
    );
  }
}

class _ErrorBanner extends StatelessWidget {
  const _ErrorBanner({required this.text, required this.onDismiss});

  final String text;
  final VoidCallback onDismiss;

  @override
  Widget build(BuildContext context) {
    final ColorScheme colors = Theme.of(context).colorScheme;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: colors.errorContainer,
        borderRadius: BorderRadius.circular(8),
      ),
      child: Row(
        children: <Widget>[
          Expanded(
            child: Text(
              text,
              style: TextStyle(color: colors.onErrorContainer),
            ),
          ),
          TextButton(onPressed: onDismiss, child: const Text('Dismiss')),
        ],
      ),
    );
  }
}

class _AnswerCard extends StatelessWidget {
  const _AnswerCard({
    required this.about,
    required this.text,
    required this.onClose,
  });

  final String? about;
  final String text;
  final VoidCallback? onClose;

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            if (about != null)
              Text(about!, style: Theme.of(context).textTheme.labelMedium),
            const SizedBox(height: 8),
            SelectableText(text, key: const Key('answer-text')),
            Align(
              alignment: Alignment.centerRight,
              child: TextButton(
                key: const Key('answer-close'),
                onPressed: onClose,
                child: const Text('Close'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _Remembered extends StatelessWidget {
  const _Remembered({
    required this.state,
    required this.onRetry,
    required this.onAsk,
    required this.onForget,
  });

  final DocumentsState state;
  final Future<void> Function() onRetry;
  final Future<void> Function(DocumentItem) onAsk;
  final Future<void> Function(DocumentItem) onForget;

  @override
  Widget build(BuildContext context) {
    switch (state.phase) {
      case DocumentsPhase.loading:
        return const Padding(
          padding: EdgeInsets.all(16),
          child: Center(child: CircularProgressIndicator()),
        );
      case DocumentsPhase.disabled:
        // Not "no documents": the feature is off, and the person should know.
        return const Text(
          'Long-term memory is switched off, so Pulse cannot keep documents. '
          'You can still ask about a file once.',
          key: Key('documents-disabled'),
        );
      case DocumentsPhase.failed:
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(state.errorMessage ?? 'Something went wrong. Try again?'),
            TextButton(
              key: const Key('documents-retry'),
              onPressed: () => unawaited(onRetry()),
              child: const Text('Try again'),
            ),
          ],
        );
      case DocumentsPhase.ready:
        if (state.items.isEmpty) {
          return const Text(
            'Nothing remembered yet.',
            key: Key('documents-empty'),
          );
        }
        return Column(
          children: <Widget>[
            for (final DocumentItem item in state.items)
              ListTile(
                key: Key('document-${item.id}'),
                contentPadding: EdgeInsets.zero,
                title: Text(item.displayTitle),
                subtitle: Text(item.statusLabel),
                enabled: item.searchable && !state.isBusy,
                onTap: item.searchable && !state.isBusy
                    ? () => unawaited(onAsk(item))
                    : null,
                trailing: IconButton(
                  tooltip: 'Forget this document',
                  icon: const Icon(Icons.delete_outline),
                  onPressed: () => unawaited(onForget(item)),
                ),
              ),
          ],
        );
    }
  }
}

/// The question, and (for a new file) the choice between answering once and
/// remembering.
class _QuestionDialog extends StatefulWidget {
  const _QuestionDialog({
    required this.title,
    this.canRemember = false,
    this.askingRemembered = false,
  });

  final String title;
  final bool canRemember;

  /// True when asking about a document Pulse already holds: one question, one
  /// button.
  final bool askingRemembered;

  @override
  State<_QuestionDialog> createState() => _QuestionDialogState();
}

class _QuestionDialogState extends State<_QuestionDialog> {
  final TextEditingController _question = TextEditingController();

  @override
  void dispose() {
    _question.dispose();
    super.dispose();
  }

  void _submit({required bool remember}) => Navigator.of(context).pop(
        _Choice(question: _question.text.trim(), remember: remember),
      );

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: Text(widget.title, maxLines: 2, overflow: TextOverflow.ellipsis),
      content: TextField(
        key: const Key('question-field'),
        controller: _question,
        autofocus: true,
        // The server reads a question from a header, and stops at 1000.
        inputFormatters: <TextInputFormatter>[
          LengthLimitingTextInputFormatter(1000),
        ],
        minLines: 1,
        maxLines: 4,
        decoration: InputDecoration(
          hintText: widget.askingRemembered
              ? 'What do you want to know?'
              : 'What do you want to know? (not needed to remember)',
          border: const OutlineInputBorder(),
        ),
      ),
      actions: <Widget>[
        TextButton(
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('Cancel'),
        ),
        if (!widget.askingRemembered && widget.canRemember)
          TextButton(
            key: const Key('remember-file'),
            onPressed: () => _submit(remember: true),
            child: const Text('Remember it'),
          ),
        ValueListenableBuilder<TextEditingValue>(
          valueListenable: _question,
          builder: (BuildContext context, TextEditingValue value, _) =>
              FilledButton(
            key: const Key('ask-file'),
            onPressed:
                value.text.trim().isEmpty ? null : () => _submit(remember: false),
            child: Text(widget.askingRemembered ? 'Ask' : 'Answer once'),
          ),
        ),
      ],
    );
  }
}
