import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import backup

REF = "a" * 20
URL = f"postgresql://petvax_backup.{REF}:secret@aws-0-us-east-1.pooler.supabase.com:5432/postgres?sslmode=disable"
ENV = {"BACKUP_DATABASE_URL": URL, "BACKUP_EXPECTED_PROJECT_REF": REF,
       "PATH": "/usr/bin", "BACKUP_R2_ENDPOINT": "https://" + "a" * 32 + ".r2.cloudflarestorage.com"}


class ConfigTests(unittest.TestCase):
    @patch("backup.Path.is_file", return_value=True)
    def test_tls_cannot_be_downgraded(self, _):
        with patch.dict(os.environ, ENV, clear=True):
            cfg = backup.database_env()
        self.assertEqual(cfg["PGSSLMODE"], "verify-full")
        self.assertEqual(cfg["PGPORT"], "5432")
        self.assertEqual(cfg["PGPASSWORD"], "secret")

    @patch("backup.Path.is_file", return_value=True)
    def test_reject_wrong_project(self, _):
        with patch.dict(os.environ, {**ENV, "BACKUP_EXPECTED_PROJECT_REF": "b" * 20}, clear=True):
            with self.assertRaises(ValueError):
                backup.database_env()

    @patch("backup.Path.is_file", return_value=True)
    def test_reject_transaction_pooler(self, _):
        with patch.dict(os.environ, {**ENV, "BACKUP_DATABASE_URL": URL.replace("5432", "6543")}, clear=True):
            with self.assertRaises(ValueError):
                backup.database_env()

    @patch("backup.Path.is_file", return_value=False)
    def test_reject_missing_cert(self, _):
        with patch.dict(os.environ, ENV, clear=True), self.assertRaises(ValueError):
            backup.database_env()

    @patch("backup.Path.is_file", return_value=True)
    def test_reject_admin_database_role(self, _):
        with patch.dict(os.environ, {**ENV, "BACKUP_DATABASE_URL": URL.replace("petvax_backup.", "postgres.")}, clear=True):
            with self.assertRaises(ValueError):
                backup.database_env()

    def test_pq_recipient_format(self):
        recipient = "age1pq1" + "q" * 2000
        with patch.dict(os.environ, {"BACKUP_AGE_RECIPIENT": recipient}, clear=True):
            self.assertEqual(backup.pq_recipient(), recipient)

    def test_reject_legacy_or_private_recipient(self):
        for key in ["age1" + "q" * 58, "AGE-SECRET-KEY-PQ-1" + "Q" * 60, "age1pq1" + "q" * 2000 + "\n"]:
            with self.subTest(key_type=key[:7]), patch.dict(os.environ, {"BACKUP_AGE_RECIPIENT": key}, clear=True):
                with self.assertRaises(ValueError):
                    backup.pq_recipient()

    def test_r2_endpoint_allowlist(self):
        with patch.dict(os.environ, ENV, clear=True):
            self.assertEqual(backup.r2_endpoint(), ENV["BACKUP_R2_ENDPOINT"])
        with patch.dict(os.environ, {**ENV, "BACKUP_R2_ENDPOINT": "https://example.com"}, clear=True):
            with self.assertRaises(ValueError):
                backup.r2_endpoint()


class ArchiveTests(unittest.TestCase):
    @patch("backup.run")
    def test_archive_read_and_table_check(self, run):
        tables = sorted(backup.REQUIRED_TABLES) + [f"table_{i}" for i in range(34)]
        run.return_value = "\n".join(f"{i}; 0 0 TABLE DATA public {t} postgres" for i, t in enumerate(tables))
        self.assertEqual(backup.validate_archive(Path("test.dump")), 38)
        self.assertEqual(run.call_count, 2)

    @patch("backup.run", return_value="1; 0 0 TABLE DATA public dogs postgres")
    def test_incomplete_archive_rejected(self, _):
        with self.assertRaises(ValueError):
            backup.validate_archive(Path("test.dump"))

    def test_encrypted_upload_verifies_ciphertext(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backup.age"
            path.write_bytes(b"ciphertext")
            client = MagicMock()
            client.get_object.return_value = {"ContentLength": 10, "Body": io.BytesIO(b"ciphertext")}
            self.assertEqual(backup.upload_verified(client, path, "database/test.age"), 10)
            self.assertEqual(client.upload_file.call_args.args[1], backup.BUCKET)
            self.assertEqual(client.upload_file.call_args.kwargs["ExtraArgs"]["Metadata"]["sha256"],
                             hashlib.sha256(b"ciphertext").hexdigest())

    def test_checksum_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backup.age"
            path.write_bytes(b"abc")
            client = MagicMock()
            client.get_object.return_value = {"ContentLength": 3, "Body": io.BytesIO(b"xyz")}
            with self.assertRaises(ValueError):
                backup.upload_verified(client, path, "database/test.age")

    def test_no_credentials_in_subprocess_arguments(self):
        with patch("backup.subprocess.run") as run:
            cfg = {"PGPASSWORD": "secret"}
            backup.run(["pg_dump", "--schema=public"], env=cfg)
            self.assertNotIn("secret", str(run.call_args.args))
            self.assertEqual(run.call_args.kwargs["stderr"], backup.subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
