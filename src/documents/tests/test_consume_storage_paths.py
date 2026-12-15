from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import TestCase

from documents.management.commands.document_consumer import _safe_consume_path
from documents.management.commands.document_consumer import _storage_from_path
from documents.models import StoragePath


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
