/// One language the interpreter can translate to and from.
///
/// The same fifteen the backend registry carries (`app/voice/languages.py`).
/// The server is the authority: it refuses a language it cannot speak, so this
/// list only decides what the pickers offer.
class InterpreterLanguage {
  const InterpreterLanguage(this.code, this.name);

  /// The primary BCP-47 subtag, lower case: `hu`, not `hu-HU`.
  final String code;

  /// The language's own name for itself, which is what a person scanning a
  /// list for theirs looks for.
  final String name;
}

const List<InterpreterLanguage> interpreterLanguages = <InterpreterLanguage>[
  InterpreterLanguage('en', 'English'),
  InterpreterLanguage('hu', 'Magyar'),
  InterpreterLanguage('de', 'Deutsch'),
  InterpreterLanguage('fr', 'Français'),
  InterpreterLanguage('es', 'Español'),
  InterpreterLanguage('it', 'Italiano'),
  InterpreterLanguage('pt', 'Português'),
  InterpreterLanguage('nl', 'Nederlands'),
  InterpreterLanguage('pl', 'Polski'),
  InterpreterLanguage('cs', 'Čeština'),
  InterpreterLanguage('sk', 'Slovenčina'),
  InterpreterLanguage('ro', 'Română'),
  InterpreterLanguage('uk', 'Українська'),
  InterpreterLanguage('tr', 'Türkçe'),
  InterpreterLanguage('ru', 'Русский'),
];

/// Whether [code] is one of the languages the interpreter can translate.
bool isInterpreterLanguage(String? code) {
  if (code == null) {
    return false;
  }
  for (final InterpreterLanguage language in interpreterLanguages) {
    if (language.code == code) {
      return true;
    }
  }
  return false;
}

/// The name to show for [code], or the code itself when it is not listed.
String interpreterLanguageName(String? code) {
  if (code == null) {
    return '';
  }
  for (final InterpreterLanguage language in interpreterLanguages) {
    if (language.code == code) {
      return language.name;
    }
  }
  return code;
}

/// The person's own language, from the phone's locale.
///
/// Falls back to English when the locale is not one of the fifteen, so the
/// picker never starts on a value it cannot show.
String defaultSelfLanguage(String localeLanguageCode) {
  final String code = localeLanguageCode.toLowerCase();
  for (final InterpreterLanguage language in interpreterLanguages) {
    if (language.code == code) {
      return code;
    }
  }
  return 'en';
}
