# Paperless Auto Metadata integration

The rules and LibreTranslate translation implementations in this directory originate from `immortalserg/ha-apps/paperless_auto_metadata` (version 1.6.0).

## Status

- `rules.py` validates rules and extracts values from OCR text, with a timeout for each regular expression.
- `executor.py` runs the "Extract metadata" workflow action after a document was parsed. It checks field types and which correspondents the document owner may see.
- The workflow editor supports editing, previewing, importing and exporting rules.
- `translation.py` is **not connected** to anything yet. See `docs/development/paperless-plus-pdf-translation.md`.

## Open

- Import the existing rules and processing state from the add-on settings file, if still required. Rules can already be transferred as JSON in the workflow editor.

Source: https://github.com/immortalserg/ha-apps/tree/main/paperless_auto_metadata
