# Paperless Auto Metadata integration

The rules and LibreTranslate translation implementations in this directory originate from `immortalserg/ha-apps/paperless_auto_metadata` (version 1.6.0). Their original implementations are preserved in this initial import to facilitate testing and migration. They are **not yet connected** to the Paperless-ngx document lifecycle, settings, database or frontend.

## Next steps

1. Add Django models/migrations for per-user rules, translation configurations and processing state.
2. Adapt the rule execution engine with regex timeouts / safe evaluation, field-type validation, ownership checks and permission-aware correspondent assignment.
3. Run metadata jobs in Celery after OCR completes; allow manual reprocessing and preview without side effects.
4. Replace external Paperless API calls with internal Django ORM and services (after verifying consistency and workflow ordering).
5. Integrate Angular configuration UI into the existing authenticated frontend.
6. Preserve the existing user's rules, translations and processing state with an importer from the add-on settings file.
7. Write integration tests for retries, loop prevention, dry-run, malformed OCR, and translation failures.

Source: https://github.com/immortalserg/ha-apps/tree/main/paperless_auto_metadata
