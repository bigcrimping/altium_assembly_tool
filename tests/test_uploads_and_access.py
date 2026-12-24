"""What a client may send, which files it may open, and who is let in."""
from __future__ import annotations

import io
import os
import unittest
from pathlib import Path
from unittest import mock

import support
import uploads
from fixtures import board_bytes, write_board, write_project
from uploads import KEEP, UploadStore, safe_stem
from web_access import BoardFolders, allowed_hosts, check_token, is_loopback, links


class Store(support.TempDirTest):
    def setUp(self):
        super().setUp()
        self.root = self.dir / "uploads"
        self.store = UploadStore(self.root)

    def receive(self, name="main.PcbDoc", content=None, **more):
        files = {"pcb": (name, io.BytesIO(board_bytes() if content is None else content))}
        files.update({kind: (n, io.BytesIO(data)) for kind, (n, data) in more.items()})
        return self.store.receive(files)

    def add(self, **options):
        with self.receive(**options) as staged:
            return self.store.store(staged)

    def test_the_same_board_comes_back_to_its_folder(self):
        first, new = self.add()
        self.assertTrue(new)
        self.assertEqual((first.pcb.name, first.pcb.parent.name), ("main.PcbDoc", first.id))
        again, new = self.add(name="renamed.PcbDoc", prj=("x.PrjPcb", b"[Design]"))
        self.assertFalse(new)
        self.assertEqual((again.pcb, again.prj.name), (first.pcb, "project.PrjPcb"))
        self.assertEqual(self.store.find(first.id), again)
        self.assertEqual([p.name for p in self.root.iterdir()], [first.id])  # nothing staged

    def test_what_is_refused(self):
        good = board_bytes()
        for name, options in {
            "no board": dict(name="main.txt"),
            "not OLE": dict(content=b"hello" * 200),
            "empty": dict(content=b""),
            "cut short": dict(content=good[:-512]),
            "only its start": dict(content=good[:600]),
            "project type": dict(prj=("x.zip", b"x")),
            "empty project": dict(prj=("x.PrjPcb", b"")),
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                with self.receive(**options):
                    pass
        with self.assertRaises(ValueError), self.store.receive({}):
            pass
        with mock.patch.object(uploads, "_MAX_SMALL", 10), self.assertRaises(ValueError):
            with self.receive(state=("x.json", b"x" * 11)):
                pass
        self.assertEqual(list(self.root.iterdir()), [])

    def test_ids_can_not_lead_elsewhere(self):
        write_board(self.dir, "main")
        for text in ("..", "", "../" + "0" * 29, "0" * 32, "A" * 32, "0" * 31 + "\n"):
            with self.subTest(text), self.assertRaises(ValueError):
                self.store.find(text)

    def test_file_names(self):
        for name, want in {
            "main.PcbDoc": "main", "../../etc/x.PcbDoc": "x", r"C:\a\b.pcbdoc": "b",
            "a:b*c?.PcbDoc": "a_b_c_", "CON.PcbDoc": "_CON", "nul.x.PcbDoc": "_nul.x",
            ".PcbDoc": "board", "Prüf (2).PcbDoc": "Prüf (2)", "x" * 200 + ".PcbDoc": "x" * 80,
        }.items():
            with self.subTest(name):
                self.assertEqual(safe_stem(name), want)

    def test_only_the_boards_opened_last_are_kept_but_all_progress(self):
        stored = []
        for i in range(KEEP + 2):
            upload, _new = self.add(name=f"b{i}.PcbDoc", content=board_bytes(note=str(i)))
            os.utime(upload.pcb, (i, i))
            stored.append(upload)
        progress = stored[0].pcb.with_suffix(".popstate.json")
        progress.write_text("{}")
        os.utime(stored[2].pcb, (1, 1))
        self.store.opened(stored[2])  # which makes it the newest
        self.assertFalse(stored[0].pcb.exists())
        self.assertTrue(progress.exists())
        self.assertFalse(stored[1].pcb.parent.exists())
        self.assertTrue(all(u.pcb.exists() for u in stored[2:]))
        # Uploaded again, it is given the name that its progress has
        again, new = self.add(name="other.PcbDoc", content=board_bytes(note="0"))
        self.assertTrue(new)
        self.assertEqual(again.pcb.name, "b0.PcbDoc")


class Folders(support.TempDirTest):
    def setUp(self):
        super().setUp()
        self.shared = self.dir / "shared"
        self.outside = self.dir / "shared-not"  # begins like the shared one
        for folder in (self.shared / "sub", self.shared / "History", self.outside):
            folder.mkdir(parents=True)
        self.board = write_board(self.shared, "a")
        self.project = write_project(self.shared, "p")
        self.nested = write_board(self.shared / "sub", "b")
        write_board(self.shared / "History", "old")
        self.secret = write_board(self.outside, "secret")
        self.folders = BoardFolders([self.shared])

    def test_check(self):
        self.assertEqual(self.folders.check(str(self.board), ".PcbDoc"), self.board)
        self.assertEqual(self.folders.check(str(self.shared / "sub" / ".." / "a.PcbDoc"), ".PcbDoc"),
                         self.board)
        messages = set()
        for path, suffix in (
            (self.secret, ".PcbDoc"), (self.shared / ".." / "shared-not" / "secret.PcbDoc", ".PcbDoc"),
            (self.outside / "none.PcbDoc", ".PcbDoc"), (self.shared / "none.PcbDoc", ".PcbDoc"),
            (self.board, ".PrjPcb"), (self.shared / "sub", ".PcbDoc"), (f"{self.board}\0", ".PcbDoc"),
        ):
            with self.subTest(path), self.assertRaises(ValueError) as refused:
                self.folders.check(str(path), suffix)
            messages.add(str(refused.exception))
        self.assertEqual(len(messages), 1)  # does not tell what exists

    def test_nothing_is_open_by_default(self):
        with self.assertRaises(ValueError):
            BoardFolders().check(str(self.board), ".PcbDoc")

    def test_a_network_path_is_not_even_looked_at(self):
        """Windows would log on to that computer."""
        with mock.patch.object(Path, "resolve", side_effect=AssertionError("looked")), \
                self.assertRaises(ValueError):
            self.folders.check(r"\\evil\share\a.PcbDoc" if os.name == "nt" else "/evil/a.PcbDoc",
                               ".PcbDoc")

    def test_links_that_lead_out(self):
        link = self.shared / "link"
        if os.name == "nt":  # a junction, which needs no special rights
            import _winapi
            _winapi.CreateJunction(str(self.outside), str(link))
        else:
            link.symlink_to(self.outside, target_is_directory=True)
        self.assertTrue((link / "secret.PcbDoc").exists())
        with self.assertRaises(ValueError):
            self.folders.check(str(link / "secret.PcbDoc"), ".PcbDoc")
        self.assertEqual([b["name"] for b in self.folders.boards()],
                         ["shared/a.PcbDoc", "shared/sub/b.PcbDoc"])

    def test_list(self):
        self.assertEqual(self.folders.boards(), [
            {"name": "shared/a.PcbDoc", "pcb": str(self.board), "prj": str(self.project)},
            {"name": "shared/sub/b.PcbDoc", "pcb": str(self.nested), "prj": ""}])
        write_project(self.shared, "q")
        self.assertEqual(self.folders.boards()[0]["prj"], "")  # which one is not clear


class Access(unittest.TestCase):
    def test_loopback(self):
        for host, want in {"127.0.0.1": True, "127.8.0.1": True, "localhost": True, "::1": True,
                           "0.0.0.0": False, "": False, "192.168.0.2": False,
                           "localhost.evil.com": False}.items():
            with self.subTest(host):
                self.assertEqual(is_loopback(host), want)

    def test_hosts(self):
        self.assertEqual(allowed_hosts("127.0.0.1"), {"127.0.0.1", "localhost", "::1"})
        with mock.patch("web_access.own_addresses", return_value=["192.168.0.2"]), \
                mock.patch("socket.gethostname", return_value="PC"):
            self.assertEqual(allowed_hosts("0.0.0.0"),
                             {"127.0.0.1", "localhost", "::1", "192.168.0.2", "pc", "pc.local"})

    def test_links(self):
        self.assertEqual(links("127.0.0.1", 80, None), ("http://127.0.0.1:80", []))
        self.assertEqual(links("::1", 80, "t"), ("http://[::1]:80/?token=t", []))
        with mock.patch("web_access.own_addresses", return_value=["192.168.0.2", "fd00::2"]):
            self.assertEqual(links("0.0.0.0", 80, "t"),
                             ("http://127.0.0.1:80/?token=t", ["http://192.168.0.2:80/?token=t"]))

    def test_tokens(self):
        self.assertEqual(check_token("a" * 16), "a" * 16)
        for token in ("", "a" * 15, "a" * 16 + ";", "a" * 16 + "\n", "ä" * 16):
            with self.subTest(token), self.assertRaises(ValueError):
                check_token(token)


if __name__ == "__main__":
    unittest.main()
