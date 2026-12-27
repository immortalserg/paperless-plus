import json
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from documents.tag_view import MANIFEST
from documents.tag_view import reconcile
from documents.tag_view import selected_tags
from documents.tag_view import shell_link


class TestTagView(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "common"
        self.originals = self.root / "documents"
        self.originals.mkdir(parents=True)
        self.source = self.originals / "Rechnung.pdf"
        self.source.write_bytes(b"original document")
        self.view = self.root / "tags"
        self.folders = ["Banks", "Banks/Revolut"]
        self.name = "Banks/Revolut/Rechnung [1].pdf"
        self.target = "../../../documents/Rechnung.pdf"
        self.desired = {
            self.name: {"kind": "linux", "target": self.target},
            self.name + ".lnk": {"kind": "windows", "target": self.target},
        }

    def run_reconcile(self, desired=None, *, apply=True):
        return reconcile(
            self.root,
            self.originals,
            self.folders,
            self.desired if desired is None else desired,
            apply=apply,
        )

    def test_preview_and_portable_links(self):
        self.assertEqual(self.run_reconcile(apply=False), ([], sorted(self.desired)))
        self.assertFalse(self.view.exists())
        self.run_reconcile()
        link = self.view / self.name
        self.assertTrue(link.is_symlink())
        self.assertEqual(str(link.readlink()), self.target)
        self.assertEqual(link.read_bytes(), self.source.read_bytes())
        shortcut = (self.view / (self.name + ".lnk")).read_bytes()
        self.assertEqual(struct.unpack_from("<I", shortcut)[0], 76)
        self.assertEqual(struct.unpack_from("<I", shortcut, 20)[0], 0x88)
        count = struct.unpack_from("<H", shortcut, 76)[0]
        self.assertEqual(
            shortcut[78 : 78 + count * 2].decode("utf-16-le"),
            self.target.replace("/", "\\"),
        )
        self.assertEqual(shortcut[78 + count * 2 :], bytes(4))
        self.assertEqual(self.run_reconcile(), ([], []))
        moved = self.root.with_name("relocated")
        self.root.rename(moved)
        self.assertEqual(
            (moved / "tags" / self.name).read_bytes(),
            b"original document",
        )

    def test_removal_preserves_source_and_unrelated_files(self):
        self.run_reconcile()
        unrelated = self.view / "Banks" / "notes.txt"
        unrelated.write_bytes(b"manual notes")
        self.run_reconcile({})
        self.assertFalse((self.view / self.name).is_symlink())
        self.assertFalse((self.view / (self.name + ".lnk")).exists())
        self.assertEqual(self.source.read_bytes(), b"original document")
        self.assertEqual(unrelated.read_bytes(), b"manual notes")

    def test_unmanaged_file_is_never_overwritten(self):
        conflict = self.view / self.name
        conflict.parent.mkdir(parents=True)
        conflict.write_bytes(b"manual file")
        with self.assertRaisesRegex(ValueError, "Unmanaged"):
            self.run_reconcile()
        self.assertEqual(conflict.read_bytes(), b"manual file")

    def test_modified_managed_shortcut_is_never_removed(self):
        self.run_reconcile()
        shortcut = self.view / (self.name + ".lnk")
        shortcut.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "modified"):
            self.run_reconcile({})
        self.assertEqual(shortcut.read_bytes(), b"changed")
        self.assertTrue((self.view / self.name).is_symlink())

    def test_symlink_folder_is_rejected(self):
        self.view.mkdir()
        (self.view / "Banks").symlink_to(self.originals, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Unsafe directory"):
            self.run_reconcile()
        self.assertEqual(list(self.originals.iterdir()), [self.source])

    def test_escape_is_rejected_before_writing(self):
        desired = {self.name: {"kind": "linux", "target": "../../../../outside.pdf"}}
        with self.assertRaisesRegex(ValueError, "outside originals"):
            self.run_reconcile(desired)
        self.assertFalse(self.view.exists())

    def test_case_collision_is_rejected(self):
        desired = {
            **self.desired,
            self.name.lower(): {"kind": "linux", "target": self.target},
        }
        with self.assertRaisesRegex(ValueError, "collision"):
            self.run_reconcile(desired)
        self.assertFalse(self.view.exists())

    def test_interruption_after_manifest_can_be_repaired(self):
        with patch.object(Path, "symlink_to", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.run_reconcile()
        manifest = json.loads((self.view / MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(manifest["links"], self.desired)
        self.run_reconcile()
        self.assertEqual((self.view / self.name).read_bytes(), self.source.read_bytes())

    def test_renaming_only_the_case_works(self):
        self.run_reconcile()
        self.folders = ["Banks", "Banks/REVOLUT"]
        name = "Banks/REVOLUT/RECHNUNG [1].pdf"
        self.run_reconcile({name: {"kind": "linux", "target": self.target}})
        self.assertEqual(
            sorted(path.name for path in (self.view / "Banks").iterdir()),
            ["REVOLUT"],
        )
        self.assertEqual((self.view / name).read_bytes(), b"original document")

    def test_only_empty_managed_folders_are_removed(self):
        self.folders = ["Banks", "Banks/Revolut", "Old", "Old/Deep"]
        self.run_reconcile()
        (self.view / "Own").mkdir()
        (self.view / "Banks" / "notes.txt").touch()
        self.folders = []
        self.run_reconcile({})
        self.assertEqual(
            sorted(path.name for path in self.view.iterdir()),
            [MANIFEST, "Banks", "Own"],
        )
        (self.view / "Banks" / "notes.txt").unlink()
        self.run_reconcile({})
        self.assertFalse((self.view / "Banks").exists())
        self.assertTrue((self.view / "Own").exists())

    def test_case_rename_does_not_hide_foreign_files(self):
        self.run_reconcile()
        (self.view / "Banks" / "Revolut" / "notes.txt").touch()
        self.folders = ["Banks", "Banks/REVOLUT"]
        with self.assertRaisesRegex(ValueError, "collision"):
            self.run_reconcile({})
        self.assertTrue((self.view / self.name).is_symlink())

    def test_manifest_without_folders_is_accepted(self):
        self.run_reconcile()
        path = self.view / MANIFEST
        state = json.loads(path.read_text(encoding="utf-8"))
        del state["folders"]
        path.write_text(json.dumps(state), encoding="utf-8")
        self.run_reconcile()
        state = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(state["folders"], self.folders)

    def test_deepest_policy_preserves_independent_branches(self):
        parents = {1: None, 2: 1, 3: 1, 4: None, 5: 2}
        assigned = {1, 2, 3, 4, 5}
        self.assertEqual(
            selected_tags(assigned, parents, "deepest_assigned"),
            {3, 4, 5},
        )
        self.assertEqual(selected_tags(assigned, parents, "all_assigned"), assigned)
        self.assertEqual(selected_tags({1}, parents, "deepest_assigned"), {1})

    def test_unicode_shell_link_and_length_limit(self):
        target = "../../documents/Счёт.pdf"
        data = shell_link(target)
        self.assertEqual(data[78:-4].decode("utf-16-le"), target.replace("/", "\\"))
        with self.assertRaisesRegex(ValueError, "260"):
            shell_link("x" * 261)
