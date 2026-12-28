"""Layout-preserving PDF translation. Sources are never modified."""


class TranslationError(Exception):
    """A document cannot be translated. The message is safe to show and log."""
