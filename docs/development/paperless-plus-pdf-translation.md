# Paperless Plus — layout-preserving PDF translation

**Status:** The engine, linked documents and the menu on the document page exist (P0–P3). Workflow, grouped search and side-by-side view are open.
**Primary discussion:** https://github.com/paperless-ngx/paperless-ngx/discussions/269

## Desired behavior

Translate PDF text **in place** as a separate rendered PDF variant, without modifying or replacing the archived original. The paper layout, page order, images, tables, monetary amounts, and other visual features should be preserved as far as practicable. The user can switch between the original and translated document (and compare side by side).

### Goals

1. Original archived document and OCR content remain immutable.
2. Provide language selector and modes: **Original / Translated / Side-by-side / Text-only**.
3. Translate using **self-hosted LibreTranslate** by default. Allow optional Ollama and explicitly opt-in remote providers.
4. Support both digital PDFs and scanned/image-only PDFs.
5. Allow translation from the document viewer or a post-OCR workflow.
6. Create a separate linked Paperless Document for each target language, with its own ID and a title ending in the language code (e.g. `_ru`, `_fr`).
7. Make both original text and translated text searchable without overwriting canonical OCR content.
8. Preserve original permissions, safely clean up derivatives, and avoid recursive translation.

## Prior art to evaluate

- Paperless feature discussion #269: https://github.com/paperless-ngx/paperless-ngx/discussions/269
- **jctots/pdf-translate** (MIT): https://github.com/jctots/pdf-translate — PyMuPDF text blocks and coordinates, re-insertion, OCR fallback, table cells, font matching, LibreTranslate/Ollama backends, side-by-side PDF, HTML view and Paperless integration. Review `pdf_utils.py`, `ocr_utils.py`, `pipeline.py`, `fonts.py`, tests and `paperless_webhook/`. The upstream README notes that visual translation alone does not necessarily update searchable OCR in the original Paperless record.
- **synchrone/paperless-translate**: https://github.com/synchrone/paperless-translate — local LibreTranslate and post-consume workflow, with translation appended to indexed content; also a separate translated document variant with backlink was discussed.
- Discussion scripts by **Pink-o** (2026-03-05): `translator-queue.py` / `translator-ocr-only.py` attached to #269, including segment-aware line/column grouping, fonts and translation modes. Read and verify source files before reuse.
- Previously suggested DeepL translation and OCR-only text search variants in the same discussion.

Do not directly copy code before reviewing repository and third-party dependency licenses/attributions. PyMuPDF has dual AGPL/commercial licensing; evaluate redistribution and integration obligations.

## Proposed architecture

### Translation service

`src/paperless_plus/translation/`: provider-agnostic interface, per-block translation, PDF geometry renderer, OCR fallback, task orchestration and tests.

- Reuse the existing `src/paperless_plus/metadata/translation.py` LibreTranslate client after extracting reusable provider logic, but **do not silently truncate long documents**: segment with batching, retries, rate limiting, timeouts, max-size controls and meaningful failures.
- Provider choices: LibreTranslate first, Ollama/OpenAI-compatible interface later, opt-in cloud services last.
- Send only necessary text to selected provider; no personal document text in logs.

### PDF extraction and rendering

1. Digital PDF: extract page number, block/span bbox, direction, font size and font style; identify text blocks and multi-column/table areas.
2. Scanned PDF: use existing OCR where possible, but obtain **geometry** via Tesseract TSV/hOCR or a compatible OCR engine. Plain `Document.content` alone does not contain word coordinates.
3. Translate per coherent text block/paragraph, preserving identifiers, amounts, dates and proper names when possible.
4. Produce a **new derivative PDF**, not an overwrite: selectively remove/cover original visible text and insert translated text at bbox, with Unicode/embedded fonts and controlled reflow/shrink/fallback. Handle cropped text, text rotation and background images with tests.
5. Keep original graphics and tables. Expose side-by-side view as optional second derivative; do not assume pixel-perfect layout in all documents.
6. Handle selectability and duplicate/missing text layers correctly for searchable output.

### Django model/API and background execution

- One active linked translation Document per `(original document, target language)`, with source revision/hash, provider/model and settings hash recorded for regeneration and deduplication. Use an explicit translation relation, distinct from ordinary document revisions.
- Store translated PDF as a separate linked Document; store full translated plain text in a language-specific long-text custom field on the original (e.g. `Translation (ru)`). Record status, error, generation timestamp and provenance; inherit owner and ACL from original.
- Permission-checked API: translate, status, cancel/retry, view/download, list versions and remove derivative. Revalidate document permissions on every read.
- Run asynchronously in Celery after OCR or on user request. Idempotent locking, retries/backoff and maximum page/size/concurrency restrictions; failed translation never blocks original ingestion.
- Cache/invalidate on OCR/document version change, respect retention, delete and backup operations.

### UI and search

- Document viewer: language selector **Original / RU / EN / DE / FR / IT / LU (only supported/available variants)**, progress, failure and retry controls.
- Modes: translated overlay PDF, side-by-side, text-only; independent download.
- Translation settings: default language/provider, per-user preference, auto-translation workflow action.
- Index original and translated custom fields and linked documents; group search results by original by default, with an option to show linked translations separately.

## Decisions for the engine (P0)

- **No PyMuPDF.** pdfminer.six (MIT), pikepdf (MPL), pypdfium2 (BSD/Apache) and fpdf2 (LGPL) are already installed with OCRmyPDF and are sufficient. No code was taken from the referenced projects.
- **One path for digital and scanned documents.** The archive version of a scan has an invisible text layer from OCR with positions, so a second OCR run is not needed. Scans without text are refused.
- **Text is removed, not hidden.** Exactly the text operators of translated blocks are replaced by a movement of equal width. Graphics, tables, images and untranslated text stay untouched. Text which cannot be removed safely, such as in forms used several times, is painted over and counted as `covered`.
- **Scanned letters** are painted over with the color of the paper. Font size and height are measured on the image, because OCR reports them inaccurately.
- **Numbers are protected.** If amounts, dates or identifiers of a block differ after translation, the block stays in the original language and is counted as `kept_original`. A number which moves within its block is accepted.
- **LibreTranslate** is the provider. Segments are sent in batches, long ones are split at sentences, and nothing is truncated. Errors never contain document text.

Known limits: rotated text and right-to-left languages are not translated, bold and italic are unknown for scans, languages need glyphs in Liberation or Noto Sans (Latin, Greek, Cyrillic), bookmarks, comments and form fields keep their language.

## Decisions for linked documents (P3)

- A translation is a `Document` with `translation_of` and `translation_language`; there is at most
  one per language. It is no version of the original: both stay visible and searchable.
- The translated text is the content of the translation, so it is found by the normal search. No
  additional custom field on the original is written, unlike proposed above.
- The original is authoritative for title, date, correspondent, type, tags, storage path, owner and
  permissions. Changes of these on the translation are reverted. Custom fields and notes are not
  copied.
- The file is stored with the original as `<name>_<language>.pdf` and moves with it. Trash,
  restore and final deletion of the original include its translations.
- The task creates the document directly, without the consumer, so no workflow, matching or
  metadata extraction runs for it.
- Translating again replaces the file of the same document. If the original got another file since
  then, the translation is shown as outdated.

## Implementation milestones

- [x] **P0.** Examine referenced implementations deeply, licenses/dependencies, architecture decision record.
- [x] **P1.** Prototype digital PDF rendering: French→Russian + German→English sample fixtures, embedded Cyrillic fonts, unchanged original PDF checksum.
- [x] **P2.** OCR geometry for scans and mixed documents, multiple columns, tables, page rotation.
- [x] **P3.** Django linked-document relation and migration, Celery job, permissions, cache, failure handling and API.
- [ ] **P4.** Viewer language selector, translated/side-by-side modes, progress and independent PDF download.
- [ ] **P5.** Workflow integration, indexing and search across languages without replacing original OCR text.
- [ ] **P6.** Provider configuration, quality tuning, long-document batching and privacy controls.
- [ ] **P7.** End-to-end tests, PostgreSQL, visual comparison fixtures, CI and Docker verification.

## Tests / acceptance criteria

- Original PDF checksum, canonical OCR content and document owner remain identical after translation.
- Digital and scanned single-page/multi-page sample PDFs produce readable translated PDF with correct page count, intact graphics, fit-to-box behavior and correct RTL/vertical-text fallback behavior.
- French and German source documents can generate Russian text using a font containing Cyrillic glyphs.
- Full original and translated custom fields searchable; linked translations can be opened individually and grouped under the original.
- Unauthorized users cannot request or download derivatives or query cached translations.
- Cancelling or failure retains all original artifacts; retries are idempotent.
- Local provider remains local; cloud translation only happens after explicit selection.
- CI tests include fixture-based PDFs, bbox assertions, extraction of translated text, and image diffs with tolerances.

## Deliberate limitations

Initial implementation will not guarantee pixel-perfect typography, complex formulas, perfect OCR, or support every writing direction. Do not silently modify archived/legal documents.

## Current development prerequisite

Merge the `feature/auto-metadata` PR before starting. All CI checks, including lint, must pass.

## Hierarchical storage and linked-document synchronization

User decision: nested storage folders must correspond to physical filesystem paths. All translated documents must reside alongside their original and follow its storage path changes.

- Extend the existing StoragePath and filename/move mechanisms rather than introduce a competing file manager. Inspect current template and migration behavior first; preserve existing installations and support nested paths.
- Example: `Finance/Banks/Spuerkeess/2026/Payment.pdf`, `Payment_ru.pdf`, `Payment_fr.pdf`. Add language suffix before extension to the original filename stem; translated document title is original title plus suffix.
- Original is authoritative for storage path, title, owner and access permissions. Synchronize linked translations on changes; do not allow independent moves to silently break the invariant. Keep original/archive media roots distinct where required by Paperless.
- Validate path components, prevent traversal and symlink escapes, handle filename collisions deterministically without overwriting existing files. Coordinate database and filesystem updates with locking, retryable operations and reconciliation after partial failures; do not claim filesystem moves are transactional with the database.
- Exclude generated translations from automatic translation and metadata extraction loops. On source revision change mark translations stale and allow regeneration without duplicate active documents.
- Proposed lifecycle: trash/restore follows original; permanent deletion of linked translations requires explicit confirmation or documented cascade policy. Deleting a translation must never delete the original.
- UI: expandable folder tree, folder navigation, move/rename original with linked translations, related documents and language selector. Existing storage path templates remain supported.
- Tests: nested paths, rename and move propagation, concurrent translation and move, permission changes, collisions, rollback/reconciliation, trash/restore, backup/export/import, migration from existing storage paths, no recursion and unchanged original checksum.

Storage hierarchy and synchronization should be implemented and tested before enabling automatic PDF translation in production.

## Filesystem tag views (user requirement)

Create a managed `tags/` tree alongside the physical document storage tree. Each hierarchical tag maps to a nested directory. Documents remain physically stored according to StoragePath; tag views contain links only, never duplicate PDFs.

- Support relative Linux symbolic links and Windows Shell Link (.lnk) files with relative target paths. Independently configurable output types: Linux, Windows, both, disabled. Use actual binary Shell Link format, not URL shortcuts. Validate Windows Explorer behavior on local disks and SMB shares; relative resolution depends on client and share configuration. Linux symlink access over SMB also depends on server/client settings.
- Example: `tags/CNS/Счета CNS/Facture.pdf` symlink targets `../../../documents/Медицина/2026/Facture.pdf`; companion `Facture.pdf.lnk` uses equivalent relative Windows path. Both trees must be exposed within the same accessible root for portability.
- Configurable hierarchy policy: ALL_ASSIGNED (links in every explicitly assigned tag) or DEEPEST_ASSIGNED (omit any assigned tag that is an ancestor of another assigned tag on the same document). Preserve independent branches and sibling tags. Example: CNS + CNS/Счета CNS + Неоплаченные yields three directories in ALL_ASSIGNED and two in DEEPEST_ASSIGNED. A parent-only assignment still creates a parent link. Proposed default: DEEPEST_ASSIGNED.
- Reconcile links on tag assignment/removal, tag rename/reparent/delete, document rename/move/trash/restore/delete, translation creation and changes, and policy changes. Proposed behavior: linked translations inherit original tags and appear alongside original in tag views; make inclusion configurable.
- Use managed manifest/ownership tracking, deterministic collision handling (document ID suffix when needed), Windows-safe names, Unicode normalization, relative path calculation and root containment. Never follow untrusted symlinks or delete target files when removing links. Do not remove unrelated user files. Provide dry-run/rebuild and repair operations, background reconciliation, and tests for interrupted updates.
- Filesystem access bypasses Django permissions: enable only for trusted administrators or explicitly permission-scoped exports/shares. Do not expose a global tag tree to ordinary users with different document ACLs. Preserve existing Paperless media roots and backup/export compatibility.
- Tests: parent/child/sibling/unrelated tag assignments, mode switch, relative target portability after moving the entire root, Windows .lnk parsing and actual Explorer/SMB integration, collisions, path traversal, rename/move propagation, trash/restore, permission isolation, no physical duplication.

Implement after hierarchical storage and linked-document synchronization; inspect existing tag hierarchy and filename machinery before adding models.

## SMB ingestion and folder-aware consumption (user requirement)

Recommend read-only SMB access to managed documents and tags, with a separate writable consume tree. Expose documents and tags within a common accessible root so relative links can resolve. Reuse existing Paperless consumer, recursive watching and storage path mechanisms; inspect current implementation before extending.

- Mirror configured hierarchical storage folders under consume/. Resolve incoming relative directory to an explicit StoragePath ID before ingestion, e.g. consume/Medical/CNS/2026/Facture.pdf -> documents/Medical/CNS/2026/Facture.pdf. Preserve existing archive/original media root conventions; these paths are logical examples.
- User decision: files in unknown, private or ambiguous folders are moved to `consume/_quarantine/<original folder>/` and never routed elsewhere. Superusers see them on the storage paths page with the current reason and can import them again, or without a folder. Files are never overwritten or deleted there. Creating folders from imports is not supported.
- Optional separate consume-by-tags tree: assign the deepest tag or all ancestor tags according to independent ingestion settings. Do not watch generated tags links or archive directories as consumer inputs. Optional folder-specific default tags, document type, correspondent and workflows. User decision: an explicit storage folder takes precedence over workflows during ingestion (consumption started and document added triggers, including AI suggestions). There is no per-workflow opt-out yet. Files in the consume root or in `unfiled/` choose no folder, so workflows and matching apply. Workflows triggered by later updates, by schedule or manually may still move a document.
- Wait for completed uploads (stable size/mtime, configurable polling, temporary extension exclusion); avoid symlink traversal, path escapes, partial files and duplicate imports. Use existing duplicate detection, retries, error/quarantine and status reporting. Remove input only after successful durable ingestion; preserve failed inputs for recovery. Never delete or overwrite archive files through SMB ingestion.
- SMB recommendations: read-only archive and tag views, writable authenticated consume share, least-privilege service account, no anonymous write. Shared filesystem access bypasses application ACLs; use separate permission-scoped shares if necessary. Do not assume SMB uploader identity is available to the consumer; use explicitly configured per-share/folder ownership and permissions.
- UI: enable folder mirroring, select unknown-folder behavior, configure per-folder defaults, show import status and errors, rebuild folder tree. Synchronize folder rename/move with ingestion mappings safely.
- Tests: nested upload, partial copy, duplicate, unknown folder, permissions, workflow precedence, rename during upload, failed import recovery, SMB polling and no recursive import of translations or tag links.

## Default unfiled storage

- Documents without an assigned storage path are stored in the reserved physical directory `unfiled/`, displayed as a localized "Unfiled" folder.
- Root storage paths with no parent remain valid named folders; their documents are not treated as unfiled merely because the folder has no parent.
- Removing a document's storage path moves its files and linked translations to the unfiled directory through the normal file mover.
- Existing installations require a controlled migration or reconciliation for previously unassigned files. Do not move files directly in a schema migration.
- The reserved folder must be protected against naming collisions and included in the ingestion routing and tag-link reconciliation tests.

## Automatic consume folder refresh

- Set `PAPERLESS_CONSUMER_RECURSIVE=true` and enable `PAPERLESS_PLUS_CONSUME_STORAGE_PATHS=true` and/or `PAPERLESS_PLUS_CONSUME_TAG_PATHS=true` as needed.
- Enabled trees are created when the consumer starts, during its periodic rescan (normally every five minutes), and after committed storage path or tag changes.
- Tag routing uses `consume/by-tags/<parent>/<child>/`. Only global tags are included.
- Storage paths and tags which have an owner, or an ancestor with an owner, are skipped. The storage paths page lists them in the import folder preview.
- Folder names are unique among siblings: `Medical/2026` and `Finance/2026` can coexist.
- `PAPERLESS_PLUS_CONSUME_TAG_MODE=all` (default) assigns every tag in the folder hierarchy. Set `PAPERLESS_PLUS_CONSUME_TAG_MODE=leaf` to assign only the final folder's tag, without automatically adding its ancestors from that route. Both modes validate the complete hierarchy.
- This setting applies only when hierarchical tag ingestion is enabled, and only to new folder imports. API, inbox tags, matching, workflows, and subsequent manual edits or hierarchy changes retain native Paperless behavior and may independently assign ancestors. Invalid mode values leave files unqueued for correction.
- Automatic refresh creates missing folders only. Renamed or deleted paths are not removed, moved, or cleared automatically; move pending files to a valid path before removing obsolete folders manually.
- `python manage.py document_consume_tree` previews the tree. Use `--apply` to create the listed directories, or add `--enabled-only` to restrict the operation to enabled routing features.

## Automatic filesystem tag view

- `PAPERLESS_PLUS_TAG_VIEW=linux|windows|both` maintains `tags/` next to `originals/`. See the configuration documentation for all settings.
- Saving, deleting, restoring or moving documents and changing tags queues one refresh for all changes within a few seconds. An hourly run catches changes which send no signal.
- Managed folders are removed once they are empty. Folders with other files in them are kept.
- Renames which only change upper and lower case are supported.
- Documents whose original file is missing are skipped and logged. Conflicts with files which are not managed stop the refresh and are logged as an error.
- Open: links to translations, once they exist, and testing the shortcuts in Windows Explorer.

## Manual filesystem tag view

The administrator-only management command previews or reconciles a managed `tags/` directory under a common, existing root containing the original media directory. Example for the standard container layout (adjust the root to your actual ORIGINALS_DIR):

```bash
python manage.py document_tag_view --root /usr/src/paperless/media/documents --mode both
python manage.py document_tag_view --root /usr/src/paperless/media/documents --mode both --apply --allow-global-view
```

- Modes: `linux` (default), `windows`, `both`, `disabled`. Disabled mode with apply removes only tracked links, not original files or directories.
- Policies: `deepest_assigned` (default) or `all_assigned`. The latter creates links for every assigned global tag; the former omits ancestors of other assigned global tags. Root documents with stored original files are included, not revision records. Only the original file is targeted; no PDF bytes are copied.
- Link names include the stable document ID, preventing duplicate titles from overwriting one another. Tag folder names are sanitized, NFC-normalized and checked case-insensitively. Ambiguous folder names fail safely; resolve collisions administratively before rebuilding.
- Windows output is a minimal Unicode relative-path Shell Link, based on Microsoft [MS-SHLLINK](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-shllink). It rejects relative targets exceeding 260 UTF-16 code units. Actual Windows Explorer and SMB resolution still require integration validation.
- The manifest records owned link paths and targets, and is atomically published before creating links. Missing managed links are recreated on the next run. Existing unowned files or modified links cause a safe stop, not an overwrite; never delete the manifest while retaining its links. Managed directories are removed once they are empty. The command serializes runs with the existing media lock.
- **Security:** files and links bypass Django ACLs. Use only a trusted administrator-accessible directory and read-only shares; never grant SMB users write access to this tree. New tag roots are created with owner-only permissions; configure service/share permissions deliberately to permit authorized access. The consume input must remain separate. The common root must be accessible to the client for relative links to resolve. Do not expose the original media tree to non-admin users.
