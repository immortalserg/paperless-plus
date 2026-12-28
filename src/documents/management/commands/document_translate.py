import os
from dataclasses import asdict
from pathlib import Path

from django.core.management.base import BaseCommand
from django.core.management.base import CommandError

from documents.models import Document
from paperless_plus.translation import TranslationError
from paperless_plus.translation.provider import LibreTranslate
from paperless_plus.translation.render import MAX_PAGES
from paperless_plus.translation.render import translate_pdf


class Command(BaseCommand):
    help = (
        "Write a translated PDF of a document, keeping its layout. The document "
        "itself and the database are not changed."
    )

    def add_arguments(self, parser):
        parser.add_argument("document_id", type=int)
        parser.add_argument("--target", required=True, help="Language, such as ru")
        parser.add_argument("--source", default="auto", help="Language of the document")
        parser.add_argument("--output", required=True, help="New PDF file")
        parser.add_argument("--max-pages", type=int, default=MAX_PAGES)

    def handle(self, *args, **options):
        document = Document.objects.filter(pk=options["document_id"]).first()
        if document is None:
            raise CommandError("Document does not exist.")
        # The archive version of a scan contains the text from OCR
        if document.has_archive_version:
            source = document.archive_path
        elif document.mime_type == "application/pdf":
            source = document.source_path
        else:
            raise CommandError("The document has no PDF version.")
        if not source.is_file():
            raise CommandError("The file of the document is missing.")

        output = Path(options["output"])
        try:
            provider = LibreTranslate(
                os.getenv("PAPERLESS_PLUS_TRANSLATE_URL"),
                os.getenv("PAPERLESS_PLUS_TRANSLATE_API_KEY", ""),
            )
            # Never replaces an existing file
            with output.open("xb") as file:
                try:
                    report = translate_pdf(
                        source,
                        file,
                        provider,
                        options["target"],
                        language=options["source"],
                        max_pages=options["max_pages"],
                    )
                except BaseException:
                    output.unlink()
                    raise
        except FileExistsError as exc:
            raise CommandError(f"{output} already exists.") from exc
        except (OSError, TranslationError) as exc:
            raise CommandError(str(exc)) from exc

        for name, value in asdict(report).items():
            self.stdout.write(f"{name}: {value}")
        self.stdout.write(self.style.SUCCESS(f"Written to {output}"))
