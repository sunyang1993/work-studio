"""Core unit tests for Work Studio (auth, rate-limiting, isolation, multi-machine merge)."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from auth_db import StudioDB, AuthError, RateLimitError
import imap_mail


class TestStudioCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        os.environ["STUDIO_ADMIN_USER"] = "admin"
        os.environ["STUDIO_ADMIN_PASS"] = "TestAdmin@2026"
        self.db = StudioDB(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bootstrap_and_login_flow(self):
        token, user = self.db.login("admin", "TestAdmin@2026", ip="127.0.0.1")
        self.assertEqual(user["username"], "admin")
        self.assertEqual(user["role"], "admin")
        self.assertEqual(self.db.get_session_user(token)["id"], user["id"])
        self.db.logout(token)
        self.assertIsNone(self.db.get_session_user(token))

    def test_brute_force_rate_limit(self):
        for _ in range(4):
            with self.assertRaises(AuthError):
                self.db.login("ghost_user", "wrong", ip="10.0.0.9")
        with self.assertRaises(RateLimitError):
            self.db.login("ghost_user", "wrong", ip="10.0.0.9")
        logs = self.db.list_audit(10)
        self.assertTrue(any(l["action"] == "login_locked" for l in logs))

    def test_multi_user_isolation_and_crud(self):
        admin = self.db.get_default_admin()
        member = self.db.create_user("alice", "Alice", "alice@example.com", "Alice@1234", role="member", use_local_host=False)
        self.assertFalse(member["useLocalHost"])
        self.assertTrue(member["ingestToken"].startswith("wst_"))

        # Isolated IMAP credentials
        self.db.set_user_imap(member["id"], "alice@example.com", "secret", "imap.example.com", 993)
        self.assertIsNone(self.db.get_user_imap(admin["id"]))
        self.assertEqual(self.db.get_user_imap(member["id"])["email"], "alice@example.com")

        # Cannot delete last admin
        with self.assertRaises(AuthError):
            self.db.delete_user(admin["id"], admin["id"])

        self.db.delete_user(admin["id"], member["id"])
        self.assertEqual(len(self.db.list_users()), 1)

    def test_multi_machine_snapshot_merge(self):
        admin = self.db.get_default_admin()
        day = "2026-12-30"
        s1 = {
            "activity": {
                "start": 1798560000000, "day": day, "at": 1798560600000, "unique": [1, 0],
                "bins": [[[5, 0, 0, 0, 0, 0, 0], 1, [10, 1, 1, 0, 1], [0, 0, 0, 0, 0]]],
                "events": [[1798560100000, 1, 0, "tool", 1]], "titles": {"1": "Mac Task"},
            },
            "services": {"codex": {"state": "ok", "items": [{"title": "Mac Task"}], "attention": 0}},
        }
        s2 = {
            "activity": {
                "start": 1798560000000, "day": day, "at": 1798560700000, "unique": [1, 1],
                "bins": [[[0, 0, 0, 0, 0, 0, 0], 0, [7, 1, 0, 0, 1], [3, 1, 0, 0, 1]]],
                "events": [[1798560200000, 1, 0, "tool", 1]], "titles": {"1": "Linux Build"},
            },
            "services": {"codex": {"state": "ok", "items": [{"title": "Linux Build"}], "attention": 1}},
        }
        self.db.save_snapshot(admin["id"], day, s1, machine="macbook")
        self.db.save_snapshot(admin["id"], day, s2, machine="linux-dev")
        merged = self.db.get_snapshot(admin["id"], day)
        self.assertEqual(len(merged["machines"]), 2)
        self.assertEqual(merged["activity"]["bins"][0][2][0], 17)
        self.assertEqual(merged["activity"]["bins"][0][3][0], 3)
        self.assertEqual(merged["services"]["codex"]["attention"], 1)
        self.assertEqual(len(merged["services"]["codex"]["items"]), 2)

    def test_imap_input_validation(self):
        with self.assertRaises(imap_mail.ImapProblem):
            imap_mail._validate_inputs("invalid-email", "pw", "imap.example.com", 993)
        with self.assertRaises(imap_mail.ImapProblem):
            imap_mail._validate_inputs("a@b.com", "pw", "bad host!", 993)
        addr, pw, host, port = imap_mail._validate_inputs("a@b.com", "pw", "imap.example.com", "993")
        self.assertEqual((addr, host, port), ("a@b.com", "imap.example.com", 993))


if __name__ == "__main__":
    unittest.main()
