"""실제 Data와 EC2에 접근하지 않고 초기 복구의 중단·재실행·보존을 검사한다."""
import hashlib
import io
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from Pipeline.setup_data import check_existing
from Storage.setup_snapshot import extract_pack, restore_pack


class SetupTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.files = {"history/tms/first.csv.gz": b"first", "history/tms/second.csv.gz": b"second"}
        self.details = {name: [len(value), hashlib.sha256(value).hexdigest()]
                        for name, value in self.files.items()}
        self.pack = {"size": 10240, "sha256": "unused", "files": self.details}
        self.name = "tms-2026-51.tar"

    def write_pack(self, path, entries):
        with tarfile.open(path, "w") as bundle:
            for name, content in entries:
                member = tarfile.TarInfo(name)
                member.size = len(content)
                bundle.addfile(member, io.BytesIO(content))

    def test_interrupted_then_partial_then_complete(self):
        first, second = [self.data / name for name in self.files]
        first.parent.mkdir(parents=True)
        first.write_bytes(b"first")
        with patch("Storage.setup_snapshot.download", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                restore_pack(self.data, self.name, self.pack)
        self.assertFalse(second.exists())
        with patch("Storage.setup_snapshot.download") as download:
            download.side_effect = lambda remote, path, digest: self.write_pack(path, self.files.items())
            self.assertEqual(restore_pack(self.data, self.name, self.pack), 1)
            self.assertEqual(restore_pack(self.data, self.name, self.pack), 0)
            download.assert_called_once()
        self.assertEqual(second.read_bytes(), b"second")

    def test_existing_conflict_is_preserved(self):
        first = self.data / next(iter(self.files))
        first.parent.mkdir(parents=True)
        first.write_bytes(b"other")
        with patch("Storage.setup_snapshot.download") as download, self.assertRaises(ValueError):
            restore_pack(self.data, self.name, self.pack)
        download.assert_not_called()
        self.assertEqual(first.read_bytes(), b"other")

    def test_rejects_missing_duplicate_unsafe_and_corrupt_content(self):
        first, second = self.files.items()
        for entries in ([first], [first, first], [("../escape", b"first")],
                        [first, (second[0], b"broken")]):
            with self.subTest(entries=entries), TemporaryDirectory(dir=self.data) as folder:
                path = Path(folder) / self.name
                self.write_pack(path, entries)
                with self.assertRaises(ValueError):
                    extract_pack(path, self.details, Path(folder))
        self.assertFalse((self.data / "escape").exists())

    def test_no_partial_publication_when_last_member_is_corrupt(self):
        first, second = self.files.items()
        with patch("Storage.setup_snapshot.download") as download:
            download.side_effect = lambda remote, path, digest: self.write_pack(
                path, [first, (second[0], b"broken")])
            with self.assertRaises(ValueError):
                restore_pack(self.data, self.name, self.pack)
        self.assertEqual(list(self.data.iterdir()), [])

    def test_newer_data_stops_initial_restore(self):
        current = self.data / "raw/ring1/2026-12-30"
        current.mkdir(parents=True)
        with self.assertRaises(ValueError):
            check_existing(self.data, {"index": {}}, {})
        self.assertTrue(current.exists())
