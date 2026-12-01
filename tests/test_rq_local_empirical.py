"""Provider-free local custody controls; no credentials or real research data."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from sigma.rq_local_empirical import private_root, read_artifact, write_new


class LocalEmpiricalTests(unittest.TestCase):
    def test_private_artifact_integrity_and_exclusive_output(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            checkout = parent / "checkout"
            checkout.mkdir()
            root = parent / "private"
            root.mkdir(mode=0o700)
            self.assertEqual(private_root(root, checkout), root)
            write_new(root, "receipt.json", {"synthetic": True})
            raw = (root / "receipt.json").read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(read_artifact(root, "receipt.json", digest), raw)
            with self.assertRaises(FileExistsError):
                write_new(root, "receipt.json", {"synthetic": False})
            with self.assertRaises(ValueError):
                read_artifact(root, "receipt.json", "0" * 64)
            with self.assertRaises(ValueError):
                read_artifact(root, "../receipt.json", digest)
            (root / "link.json").symlink_to(root / "receipt.json")
            with self.assertRaises(OSError):
                read_artifact(root, "link.json", digest)
            (root / "receipt.json").chmod(0o644)
            with self.assertRaises(ValueError):
                read_artifact(root, "receipt.json", digest)
            root.chmod(0o755)
            with self.assertRaises(ValueError):
                private_root(root, checkout)


if __name__ == "__main__":
    unittest.main()
