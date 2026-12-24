import os
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from documents.management.commands.document_consumer import _refresh_configured_consume_tree
from documents.management.commands.document_consumer import _safe_consume_path
from documents.management.commands.document_consumer import _storage_from_path
from documents.models import StoragePath
from documents.models import Tag


class TestConsumeStoragePaths(TestCase):
    def setUp(self):
        super().setUp()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.consume = self.root / "consume"
        self.consume.mkdir()
        self.parent = StoragePath.objects.create(name="Medical", path="{title}")
        self.child = StoragePath.objects.create(
            name="CNS",
            path="{title}",
            parent=self.parent,
        )

    def test_nested_folder(self):
        path = self.consume / "Medical" / "CNS" / "invoice.pdf"
        path.parent.mkdir(parents=True)
        path.touch()
        self.assertEqual(_storage_from_path(path, self.consume), self.child.pk)

    def test_unfiled(self):
        path = self.consume / "unfiled" / "invoice.pdf"
        path.parent.mkdir()
        path.touch()
        self.assertIsNone(_storage_from_path(path, self.consume))

    def test_unknown_folder(self):
        path = self.consume / "Unknown" / "invoice.pdf"
        path.parent.mkdir()
        path.touch()
        with self.assertRaises(ValueError):
            _storage_from_path(path, self.consume)

    def test_external_symlink(self):
        target = self.root / "outside.pdf"
        target.touch()
        link = self.consume / "link.pdf"
        link.symlink_to(target)
        self.assertFalse(_safe_consume_path(link, self.consume))

    def test_internal_directory_symlink(self):
        target = self.consume / "Medical"
        target.mkdir()
        (target / "invoice.pdf").touch()
        link = self.consume / "alias"
        link.symlink_to(target, target_is_directory=True)
        self.assertFalse(
            _safe_consume_path(link / "invoice.pdf", self.consume),
        )

    def test_parent_traversal(self):
        self.assertFalse(
            _safe_consume_path(self.consume / ".." / "outside.pdf", self.consume),
        )


class TestConsumeTreeRefresh(TestCase):
    def setUp(self):
        super().setUp()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.consume = self.root / "consume"
        self.consume.mkdir()
        self.enterContext(self.settings(CONSUMPTION_DIR=self.consume))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "PAPERLESS_PLUS_CONSUME_STORAGE_PATHS": "false",
                    "PAPERLESS_PLUS_CONSUME_TAG_PATHS": "true",
                },
            ),
        )
        self.parent = Tag.objects.create(name="Banks")
        self.child = Tag.objects.create(name="Revolut", tn_parent=self.parent)
        StoragePath.objects.create(name="Medical", path="{title}")

    def test_preview_does_not_create_folders(self):
        output = StringIO()
        call_command("document_consume_tree", stdout=output)
        self.assertIn(str(Path("by-tags") / "Banks" / "Revolut"), output.getvalue())
        self.assertEqual(list(self.consume.iterdir()), [])

    def test_refresh_creates_only_enabled_tree(self):
        _refresh_configured_consume_tree(self.consume)
        folder = self.consume / "by-tags" / "Banks" / "Revolut"
        self.assertTrue(folder.is_dir())
        self.assertFalse((self.consume / "Medical").exists())
        self.assertFalse((self.consume / "unfiled").exists())

        folder.rmdir()
        _refresh_configured_consume_tree(self.consume)
        self.assertTrue(folder.is_dir())

    def test_custom_consume_directory_is_not_modified(self):
        other = self.root / "other"
        other.mkdir()
        _refresh_configured_consume_tree(other)
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual(list(self.consume.iterdir()), [])

    def test_tag_rename_preserves_existing_uploads(self):
        _refresh_configured_consume_tree(self.consume)
        pending = self.consume / "by-tags" / "Banks" / "Revolut" / "pending.pdf"
        pending.write_bytes(b"pending upload")
        with self.captureOnCommitCallbacks(execute=True):
            self.child.name = "Statements"
            self.child.save()
        self.assertTrue((self.consume / "by-tags" / "Banks" / "Statements").is_dir())
        self.assertEqual(pending.read_bytes(), b"pending upload")

    def test_disabled_features_do_not_create_folders(self):
        with patch.dict(os.environ, {"PAPERLESS_PLUS_CONSUME_TAG_PATHS": "false"}):
            _refresh_configured_consume_tree(self.consume)
        self.assertEqual(list(self.consume.iterdir()), [])
