"""The browser-mode server, through Flask's test client. Opens no network port."""
from __future__ import annotations

import csv
import gzip
import io
import json
import re
import socket
import unittest
from pathlib import Path
from unittest import mock

import support
from fixtures import BOM_PARTS, BoardLoader, board_bytes, write_board, write_project
from live_events import EventHub

if support.HAS_FLASK:
    from web_server import WebServer

PORT = 4321
TOKEN = "test-token-0123456789"
R = 4  # the row of R1, R2 (top) and R4 (bottom)


@unittest.skipUnless(support.HAS_FLASK, "Flask is not installed")
class ServerTest(support.TempDirTest):
    TOKEN: str | None = None

    def setUp(self):
        super().setUp()
        self.boards = self.dir / "boards"
        self.boards.mkdir()
        self.board = write_board(self.boards)
        self.loader = BoardLoader()
        patch = self.loader.patch()
        patch.start()
        self.addCleanup(patch.stop)
        self.server = self.make_server()
        self.client = self.server._app.test_client()

    def make_server(self, **options) -> WebServer:
        return WebServer(PORT, token=self.TOKEN, uploads_dir=self.dir / "uploads",
                         **{"board_folders": [self.boards], **options})

    def request(self, method: str, url: str, **options):
        headers = {"Host": f"127.0.0.1:{PORT}", **options.pop("headers", {})}
        options.setdefault("buffered", True)
        return self.client.open(url, method=method, headers=headers, **options)

    def get(self, url: str, **options):
        return self.request("GET", url, **options)

    def post(self, url: str, status: int = 200, **body) -> dict:
        response = self.request("POST", url, json=body)
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        return response.json

    def ok(self, url: str, **body) -> dict:
        reply = self.post(url, **body)
        self.assertTrue(reply["ok"], reply)
        return reply

    def data(self, **query) -> dict:
        return self.get("/api/data", query_string=query).json

    @property
    def state_file(self) -> Path:
        return self.board.with_suffix(".popstate.json")

    def saved(self) -> dict:
        return json.loads(self.state_file.read_text(encoding="utf-8"))


class LoadedTest(ServerTest):
    def setUp(self):
        super().setUp()
        self.server.load(self.board)


class Guard(ServerTest):
    """Other web pages in the user's browser must not reach the server."""

    def test_host(self):
        for host, status in {
            f"127.0.0.1:{PORT}": 200, f"localhost:{PORT}": 200, f"[::1]:{PORT}": 200,
            "evil.com": 403, f"evil.com:{PORT}": 403, "127.0.0.1:80": 403, "127.0.0.1": 403,
            "": 403, f"127.0.0.1.evil.com:{PORT}": 403, "[": 403, "localhost:x": 403,
        }.items():
            with self.subTest(host):
                self.assertEqual(self.get("/api/data", headers={"Host": host}).status_code, status)

    def test_origin(self):
        for origin, status in {f"http://127.0.0.1:{PORT}": 200, "http://evil.com": 403,
                               "null": 403, f"http://localhost:{PORT}": 403,
                               f"https://127.0.0.1:{PORT}": 403}.items():
            with self.subTest(origin):
                self.assertEqual(self.get("/api/data", headers={"Origin": origin}).status_code,
                                 status)

    def test_a_post_needs_a_json_object(self):
        for name, options, status in (
            ("form", dict(data={"a": "b"}), 415), ("text", dict(data="{}"), 415),
            ("text as JSON", dict(data="{}", content_type="text/plain"), 415),
            ("a list", dict(json=[]), 400), ("broken", dict(data="{", content_type="application/json"), 400),
            ("huge", dict(json={"x": "x" * (1 << 20)}), 413), ("good", dict(json={}), 200),
        ):
            with self.subTest(name):
                self.assertEqual(self.request("POST", "/api/toggle", **options).status_code, status)

    def test_an_upload_needs_our_header(self):
        def upload(**headers):
            return self.request("POST", "/api/upload", headers=headers,
                                data={"pcb": (io.BytesIO(board_bytes()), "a.PcbDoc")}).status_code

        self.assertEqual(upload(), 403)
        self.assertEqual(upload(**{"X-Requested-With": "altium-assembly-tool"}), 200)

    def test_events_are_not_for_other_sites(self):
        response = self.get("/api/events", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(response.status_code, 403)

    def test_methods(self):
        self.assertEqual(self.get("/api/toggle").status_code, 405)

    def test_pages(self):
        self.assertIn(b"<!DOCTYPE html>", self.get("/").data)
        self.assertEqual(self.get("/static/app.js").status_code, 200)
        self.assertEqual(self.get("/favicon.svg").status_code, 200)
        self.assertEqual(self.get("/static/../web_server.py").status_code, 404)


class Token(ServerTest):
    TOKEN = TOKEN

    def log_in(self):
        self.assertEqual(self.get(f"/?token={TOKEN}").status_code, 302)

    def test_nothing_without_it(self):
        for method, url in (("GET", "/"), ("GET", "/static/app.js"), ("GET", "/api/data"),
                            ("GET", "/api/events"), ("GET", "/api/svg"), ("GET", "/api/boards"),
                            ("GET", "/api/progress"), ("GET", "/api/export/bom"),
                            ("GET", "/?token=wrong"), ("GET", "/?token=%C3%A4"),
                            ("GET", f"/api/data?token={TOKEN}"),
                            ("POST", "/api/load"), ("POST", "/api/upload")):
            with self.subTest(method=method, url=url):
                self.assertEqual(self.request(method, url).status_code, 403)

    def test_the_link_sets_a_cookie(self):
        response = self.get(f"/?token={TOKEN}")
        self.assertEqual((response.status_code, response.headers["Location"]), (302, "/"))
        cookie = response.headers["Set-Cookie"]
        self.assertIn(f"assembly_tool_{PORT}=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertEqual(self.data()["loaded"], False)

    def test_one_is_made_up_when_others_can_reach_the_server(self):
        first, second = (WebServer(PORT, host="0.0.0.0")._token for _ in range(2))
        self.assertGreaterEqual(len(first), 16)
        self.assertNotEqual(first, second)

    def test_only_shared_folders_can_be_opened(self):
        self.log_in()
        outside = write_board(self.dir, "secret")
        self.ok("/api/load", pcb_path=str(self.board))
        for path in (outside, self.dir / "none.PcbDoc"):
            reply = self.post("/api/load", pcb_path=str(path))
            self.assertIn("not in a folder shared", reply["error"])
        project = write_project(self.dir)
        self.assertFalse(self.post("/api/load", pcb_path=str(self.board),
                                   prj_path=str(project))["ok"])
        self.assertEqual(self.get("/api/boards").json["paths"], False)

    def test_the_project_beside_a_shared_board_is_used(self):
        self.log_in()
        write_project(self.boards)
        self.ok("/api/load", pcb_path=str(self.board))
        self.assertEqual(self.data()["active_variant"], "Low cost")

    def test_but_not_if_it_is_a_link_that_leads_out(self):
        self.log_in()
        try:
            (self.boards / "p.PrjPcb").symlink_to(write_project(self.dir))
        except OSError:
            self.skipTest("this user may not make symbolic links")
        self.ok("/api/load", pcb_path=str(self.board))
        self.assertEqual(self.data()["variants"], ["[No Variations]"])


class Load(ServerTest):
    def test_before_a_board_is_open(self):
        self.assertFalse(self.data()["loaded"])
        self.assertEqual(self.get("/api/svg").status_code, 503)
        self.assertEqual(self.get("/api/progress").status_code, 409)
        self.assertEqual(self.get("/api/export/bom").status_code, 409)
        self.assertFalse(self.get("/api/units").json["ok"])
        for url, body in (("/api/toggle", {"designator": "R1"}),
                          ("/api/set_placed", {"designators": ["R1"], "placed": True}),
                          ("/api/set_variant", {}), ("/api/units/add", {}),
                          ("/api/board_changed", {"fresh": True}),
                          ("/api/note/part", {"designator": "R1", "flag": "", "text": ""})):
            with self.subTest(url):
                self.assertFalse(self.post(url, **body)["ok"])

    def test_load(self):
        self.assertEqual(self.ok("/api/load", pcb_path=str(self.board))["board_name"],
                         "board.PcbDoc")
        data = self.data()
        self.assertEqual((data["loaded"], data["units_total"], len(data["bom"])),
                         (True, BOM_PARTS, 8))
        self.assertEqual(data["bom"][R]["designators"], ["R1", "R2", "R4"])
        self.assertEqual(data["bounds"]["C1"], [8, 9, 12, 11])
        self.assertEqual(data["hidden"]["TOP"], ["C3", "R4", "U2"])
        self.assertEqual(data["other_sides"], {"MH1": "TOP", "TP1": "BOTTOM"})
        self.assertEqual(data["instances"], {})

    def test_parts_that_share_a_designator(self):
        self.server.load(write_board(self.boards, rename={"R2": "R1"}))
        self.assertEqual(self.data()["instances"], {"R1": [[8, 29, 12, 31], [18, 29, 22, 31]]})

    def test_errors(self):
        for body, error in (({}, "No path"), ({"pcb_path": str(self.dir / "x.PcbDoc")}, "not found"),
                            ({"pcb_path": str(write_project(self.dir))}, "Unsupported"),
                            ({"pcb_path": str(self.board), "prj_path": "nowhere.PrjPcb"}, "nowhere"),
                            ({"upload": "../x"}, "no longer stored")):
            with self.subTest(error):
                self.assertIn(error, self.post("/api/load", **body)["error"])

    def test_a_failed_load_keeps_the_open_board(self):
        self.server.load(self.board)
        bad = self.boards / "bad.PcbDoc"
        bad.write_bytes(b"x")
        self.assertFalse(self.post("/api/load", pcb_path=str(bad))["ok"])
        self.assertEqual(self.data()["board_name"], "board.PcbDoc")

    def test_the_only_project_next_to_the_board_is_used(self):
        """As in the desktop app, and as the command line does it."""
        project = write_project(self.boards)
        self.server.load(self.board)
        data = self.data()
        self.assertEqual((data["active_variant"], data["variants"]),
                         ("Low cost", ["[No Variations]", "Low cost", "Full"]))
        self.assertEqual(sorted(data["dnp"]), ["C2", "R3"])
        self.ok("/api/toggle", designator="R1")
        self.server.load(self.board)
        self.assertIsNone(self.data()["load_warning"])
        write_project(self.boards, "another")  # now it is not clear which
        self.server.load(self.board)
        self.assertEqual(self.data()["variants"], ["[No Variations]"])
        self.assertIn("project is not loaded", self.data()["load_warning"])
        self.server.load(self.board, project)
        self.assertEqual(self.data()["active_variant"], "Low cost")

    def test_an_unreadable_project_next_to_the_board(self):
        write_project(self.boards)
        with mock.patch("web_server.parse_prjpcb_variants", side_effect=OSError("locked")):
            self.server.load(self.board)
            self.assertTrue(self.data()["loaded"])
            with self.assertRaises(OSError):
                self.server.load(self.board, self.boards / "project.PrjPcb")

    def test_variants_do_not_outlive_their_board(self):
        self.server.load(self.board, write_project(self.dir))
        self.server.load(write_board(self.boards, "other"))
        self.assertEqual(self.data()["variants"], ["[No Variations]"])
        self.assertEqual(self.data()["dnp"], [])

    def test_unreadable_progress_is_reported_and_kept(self):
        self.state_file.write_text("{broken", encoding="utf-8")
        self.server.load(self.board)
        self.assertIn("Could not read board.popstate.json", self.data()["warning"])
        self.ok("/api/toggle", designator="R1")
        self.assertIsNone(self.data()["load_warning"])
        self.assertEqual((self.boards / "board.popstate.bak.json").read_text(), "{broken")

    def test_boards(self):
        reply = self.get("/api/boards").json
        self.assertEqual([b["name"] for b in reply["boards"]], ["boards/board.PcbDoc"])
        self.assertTrue(reply["paths"])

    def test_svg(self):
        self.server.load(self.board)
        plain = self.get("/api/svg")
        packed = self.get("/api/svg", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(gzip.decompress(packed.data), plain.data)
        self.assertNotEqual(plain.headers["ETag"], packed.headers["ETag"])
        again = self.get("/api/svg", headers={"If-None-Match": plain.headers["ETag"]})
        self.assertEqual((again.status_code, again.data), (304, b""))


class Placing(LoadedTest):
    def test_toggle(self):
        reply = self.ok("/api/toggle", designator="R1", step=R)
        self.assertEqual((reply["now_placed"], reply["bom_row"]["placed_count"]), (True, 1))
        self.assertEqual(self.saved()["units"][0]["placed"], ["R1"])
        self.assertFalse(self.ok("/api/toggle", designator="R1")["now_placed"])

    def test_the_wanted_state_can_be_sent_twice(self):
        for _ in range(2):
            self.assertTrue(self.ok("/api/toggle", designator="R1", placed=True)["now_placed"])
        revision = self.data()["revision"]
        self.ok("/api/toggle", designator="R1", placed=True)
        self.assertEqual(self.data()["revision"], revision)

    def test_refusals(self):
        for body, error in (({"designator": "R4"}, "wrong side"),
                            ({"designator": "C1", "step": R}, "not in current step"),
                            ({"designator": "MH1"}, "not in the BOM"),
                            ({"designator": "TP1", "placed": True}, "not in the BOM")):
            with self.subTest(error):
                self.assertEqual(self.post("/api/toggle", **body)["error"], error)
        self.assertFalse(self.state_file.exists())
        self.ok("/api/toggle", designator="R4", side="bottom")
        for body in ({"designator": 1}, {"designator": "R1", "step": "1"},
                     {"designator": "R1", "placed": 1}, {"designator": "R1", "side": None}):
            with self.subTest(body):
                self.post("/api/toggle", 400, **body)

    def test_several_or_none(self):
        self.ok("/api/set_placed", designators=["R1", "R2"], placed=True, step=R)
        for body, error in (({"designators": ["C1", "R4"]}, "wrong side"),
                            ({"designators": ["R1", "C1"], "step": R}, "not in current step"),
                            ({"designators": ["C1", "MH1"]}, "not in the BOM"),
                            ({"designators": []}, "no designators")):
            with self.subTest(error):
                self.assertEqual(self.post("/api/set_placed", placed=True, **body)["error"], error)
        self.assertEqual(sorted(self.data()["placed"]), ["R1", "R2"])

    def test_a_failed_save_is_reported(self):
        with mock.patch("population_state.os.replace", side_effect=OSError("disk full")):
            reply = self.ok("/api/toggle", designator="R1")
        self.assertIn("NOT saved: disk full", reply["warning"])
        self.assertIn("disk full", self.data()["save_warning"])
        self.ok("/api/toggle", designator="R2")
        self.assertIsNone(self.data()["save_warning"])

    def test_a_page_that_is_behind_has_to_catch_up(self):
        data = self.data()
        self.ok("/api/units/add")
        for body in ({"board": "x"}, {"variant": "Low cost"}, {"unit": "gone"}):
            with self.subTest(body):
                reply = self.post("/api/toggle", designator="R1", **body)
                self.assertEqual((reply["ok"], reply.get("resync")), (False, True))
        self.ok("/api/toggle", designator="R1", board=data["board"], variant=data["active_variant"],
                unit=data["active_unit"])


class Variants(ServerTest):
    def setUp(self):
        super().setUp()
        write_project(self.boards)
        self.server.load(self.board)

    def test_bom_of_the_variant(self):
        data = self.data()
        row = next(r for r in data["bom"] if r["designators"] == ["R1"])
        self.assertEqual((row["comment"], row["variant_badge"]), ("4k7", "ALT"))
        self.assertIn("alternate for 10k", row["variant_note"])
        self.assertEqual(data["variant_note"], "2 substituted part(s)")
        reply = self.ok("/api/set_variant", variant="Full")
        self.assertEqual((reply["active_variant"], reply["dnp"], len(reply["bom"])),
                         ("Full", [], 8))

    def test_it_is_remembered_once_there_is_progress(self):
        self.ok("/api/set_variant", variant="Full")
        self.assertFalse(self.state_file.exists())
        self.ok("/api/toggle", designator="R2")
        self.ok("/api/set_variant", variant="[No Variations]")
        self.server.load(self.board)
        self.assertEqual(self.data()["active_variant"], "[No Variations]")

    def test_an_unknown_one_changes_nothing(self):
        self.assertEqual(self.ok("/api/set_variant", variant="x")["active_variant"], "Low cost")


class Units(LoadedTest):
    def test_life_of_a_unit(self):
        first = self.data()["active_unit"]
        self.ok("/api/toggle", designator="R1")
        reply = self.ok("/api/units/add")
        second = reply["active_unit"]
        self.assertEqual(([u["label"] for u in reply["units"]], reply["placed"]),
                         (["Unit 1", "Unit 2"], []))
        self.ok("/api/units/rename", id=second, label="B")
        self.assertIn("already", self.post("/api/units/rename", id=second, label="unit 1")["error"])
        # A page works on the unit it names, whichever was used last
        self.ok("/api/toggle", designator="R2", unit=first)
        self.assertEqual(sorted(self.data(unit=first)["placed"]), ["R1", "R2"])
        self.assertEqual(self.data(unit=second)["placed"], [])
        self.assertEqual(self.ok("/api/units/select", id=second)["active_unit"], second)
        self.assertEqual([u["done"] for u in self.get("/api/units").json["units"]], [2, 0])
        self.ok("/api/units/delete", id=first)
        self.assertIn("last unit", self.post("/api/units/delete", id=second)["error"])
        self.assertEqual([u["label"] for u in self.saved()["units"]], ["B"])
        self.assertEqual(self.data(unit=first)["active_unit"], second)

    def test_field_types(self):
        self.post("/api/units/add", 400, label=1)
        self.assertIn("no such unit", self.post("/api/units/delete", id="x")["error"])


class Notes(LoadedTest):
    def test_part(self):
        reply = self.ok("/api/note/part", designator="R1", flag="problem", text=" x ")
        self.assertEqual(reply["part_notes"], {"R1": {"flag": "problem", "text": "x"}})
        self.assertEqual(reply["units"][0]["issues"], 1)
        self.ok("/api/note/part", designator="R1", flag="", text="")
        self.assertEqual(self.data()["part_notes"], {})

    def test_line(self):
        key = self.data()["bom"][1]["key"]
        self.ok("/api/note/line", key=key, flag="", text="reel B")
        self.assertEqual(self.data()["line_notes"], {key: {"flag": "", "text": "reel B"}})
        self.assertEqual(self.saved()["line_notes"][0]["key"], ["desc", "LED green 0603", "", "0603"])

    def test_someone_else_changed_it(self):
        first = {"flag": "", "text": "mine"}
        self.ok("/api/note/part", designator="R1", **first, was={"flag": "", "text": ""})
        reply = self.post("/api/note/part", designator="R1", flag="", text="yours",
                          was={"flag": "", "text": ""})
        self.assertEqual((reply["ok"], reply["conflict"]), (False, first))
        self.ok("/api/note/part", designator="R1", flag="", text="yours", was=first)

    def test_refusals(self):
        note = {"flag": "", "text": "x"}
        self.post("/api/note/else", 404, **note)
        self.post("/api/note/part", 400, designator="R1", flag="", text=1)
        for url, body in (("part", {"designator": "X9", **note}), ("line", {"key": "x", **note}),
                          ("part", {"designator": "R1", "flag": "x", "text": ""}),
                          ("part", {"designator": "R1", "flag": "", "text": "x" * 501})):
            with self.subTest(body):
                self.assertFalse(self.post(f"/api/note/{url}", **body)["ok"])
        self.assertFalse(self.state_file.exists())


class BoardChanged(ServerTest):
    def setUp(self):
        super().setUp()
        self.server.load(self.board)
        self.ok("/api/toggle", designator="R1")
        self.board.write_bytes(board_bytes(note="revised"))
        self.server.load(self.board)

    def test_it_is_asked_until_answered(self):
        self.assertTrue(self.data()["board_changed"])
        self.ok("/api/toggle", designator="R2")
        self.server.load(self.board)
        self.assertTrue(self.data()["board_changed"])

    def test_keep(self):
        reply = self.ok("/api/board_changed", fresh=False)
        self.assertEqual((reply["placed"], reply["board_changed"]), (["R1"], False))
        self.server.load(self.board)
        self.assertFalse(self.data()["board_changed"])
        self.assertTrue(self.post("/api/board_changed", fresh=False)["resync"])

    def test_start_fresh(self):
        reply = self.ok("/api/board_changed", fresh=True)
        self.assertEqual((reply["placed"], reply["backup"]), ([], "board.popstate.bak.json"))
        self.assertTrue((self.boards / reply["backup"]).exists())

    def test_field_type(self):
        self.post("/api/board_changed", 400, fresh="yes")


class Exports(LoadedTest):
    def export(self, kind: str, status: int = 200, **query):
        response = self.get(f"/api/export/{kind}", query_string=query)
        self.assertEqual(response.status_code, status, response.get_data(as_text=True)[:300])
        return response

    def rows(self, **query) -> list[list[str]]:
        text = self.export("bom", **query).data.decode("utf-8-sig")
        return [row[2:3] for row in csv.reader(io.StringIO(text))][1:]

    def test_order_and_rows(self):
        self.assertEqual(len(self.rows()), 8)
        self.assertEqual(self.rows(order="7,6,5,4,3,2,1,0", shown="4,7"), [["LDO"], ["10k"]])
        self.ok("/api/set_placed", designators=["J1"], placed=True)
        self.assertEqual(len(self.rows(skip_complete="1")), 7)

    def test_files(self):
        for kind, name in (("bom", "board_BOM.csv"), ("report", "board_progress.html"),
                           ("sheets", "board_assembly.html")):
            response = self.export(kind)
            self.assertIn(name, response.headers["Content-Disposition"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        response = self.get("/api/progress")
        self.assertIn("board.popstate.json", response.headers["Content-Disposition"])
        self.assertEqual(response.json["version"], 2)

    def test_refusals(self):
        self.export("x", 404)
        self.export("bom", 400, order="a")
        self.assertTrue(self.export("bom", 409, order="0,1").json["resync"])
        self.assertTrue(self.export("bom", 409, variant="x").json["resync"])
        self.export("sheets", 409, shown="")


class Upload(ServerTest):
    TOKEN = TOKEN

    def setUp(self):
        super().setUp()
        self.get(f"/?token={TOKEN}")

    def upload(self, status: int = 200, pcb: bytes | None = None, **more) -> dict:
        files = {"pcb": (io.BytesIO(board_bytes() if pcb is None else pcb), "mine.PcbDoc")}
        files.update({kind: (io.BytesIO(data), name) for kind, (name, data) in more.items()})
        response = self.request("POST", "/api/upload", data=files,
                                headers={"X-Requested-With": "altium-assembly-tool"})
        self.assertEqual(response.status_code, status, response.get_data(as_text=True))
        return response.json

    def test_upload_and_come_back(self):
        reply = self.upload()
        self.assertEqual((reply["board_name"], reply["resumed"]), ("mine.PcbDoc", False))
        self.assertEqual(self.data()["variants"], ["[No Variations]"])
        self.ok("/api/toggle", designator="R1")
        self.assertTrue(self.upload()["resumed"])
        self.assertEqual(self.data()["placed"], ["R1"])
        self.ok("/api/load", upload=reply["upload"])

    def test_with_project_and_progress(self):
        progress = json.dumps({"placed": ["R2"]}).encode()
        self.upload(prj=("p.PrjPcb", write_project(self.dir).read_bytes()),
                    state=("s.json", progress))
        data = self.data()
        self.assertEqual((data["active_variant"], data["placed"]), ("Low cost", ["R2"]))

    def test_refused_uploads_leave_nothing(self):
        magic = board_bytes()[:8]
        self.upload(400, pcb=b"hello" * 100)
        self.upload(400, pcb=magic + bytes(600))
        self.upload(400, state=("s.json", b"{"))
        self.upload(400, state=("s.json", b"[" * 100000))
        self.upload(400, pcb=board_bytes().replace(b"MADE-UP", b"UNKNOWN"))
        self.assertEqual(list((self.dir / "uploads").iterdir()), [])
        self.assertFalse(self.data()["loaded"])


class Events(LoadedTest):
    def setUp(self):
        super().setUp()
        self.page = self.server._hub.connect("page", {})
        self.events()

    def events(self) -> list[tuple[str, dict]]:
        found = []
        while not self.page.queue.empty():
            name, data = re.fullmatch(r"event: (\w+)\ndata: (.*)\n\n",
                                      self.page.queue.get_nowait()).groups()
            found.append((name, json.loads(data)))
        return found

    def test_every_change_is_told_once_and_in_order(self):
        revision = self.data()["revision"]
        self.ok("/api/toggle", designator="R1", client="me")
        self.ok("/api/note/part", designator="R1", flag="", text="x")
        self.ok("/api/units/add")
        self.server.load(self.board)
        events = self.events()
        self.assertEqual([name for name, _ in events], ["placement", "notes", "units", "board"])
        self.assertEqual([e["revision"] for _, e in events],
                         [revision + i for i in range(1, 5)])
        self.assertEqual((events[0][1]["client"], events[0][1]["designators"]), ("me", ["R1"]))

    def test_showing_another_unit_concerns_nobody_else(self):
        self.ok("/api/units/select", id=self.data()["active_unit"])
        self.assertEqual(self.events(), [])

    def test_a_failed_save_is_told(self):
        with mock.patch("population_state.os.replace", side_effect=OSError("full")):
            self.ok("/api/toggle", designator="R1")
        self.assertIn("saved", [name for name, _ in self.events()])

    def test_stream(self):
        response = self.get("/api/events?client=x", buffered=False)
        self.assertEqual(response.mimetype, "text/event-stream")
        stream = response.iter_encoded()
        self.assertEqual(next(stream), b"retry: 1000\n\n")
        self.assertIn(self.server._session.encode(), next(stream))
        self.assertEqual(self.server._hub.count, 2)
        response.close()
        self.assertEqual(self.server._hub.count, 1)


class Hub(unittest.TestCase):
    """live_events.py by itself."""

    def test_stream_and_heartbeat(self):
        hub = EventHub(heartbeat=0.01)
        client = hub.connect("a", {"revision": 3})
        stream = hub.stream(client, None)
        first = [next(stream) for _ in range(4)]
        self.assertEqual(first, ["retry: 1000\n\n", 'event: hello\ndata: {"revision": 3}\n\n',
                                 'event: clients\ndata: {"count": 1}\n\n',
                                 "event: ping\ndata: {}\n\n"])
        hub.publish("x", {})
        self.assertIn("event: x\ndata: {}\n\n", [next(stream) for _ in range(2)])
        hub.close()
        with self.assertRaises(StopIteration):
            while True:
                next(stream)

    def test_limit_and_reconnecting(self):
        hub = EventHub(max_clients=2)
        old = hub.connect("a", {})
        hub.connect("b", {})
        self.assertIsNone(hub.connect("c", {}))
        self.assertIsNotNone(hub.connect("a", {}))  # takes the place of its old stream
        self.assertTrue(old.dropped)
        self.assertEqual(hub.count, 2)

    def test_a_client_that_does_not_read_is_dropped(self):
        hub = EventHub()
        slow = hub.connect("slow", {})
        for _ in range(200):
            hub.publish("x", {})
        self.assertTrue(slow.dropped)
        self.assertEqual(hub.count, 0)

    def test_a_closed_connection_is_noticed(self):
        hub = EventHub(heartbeat=0.01)
        ours, theirs = socket.socketpair()
        with ours:
            theirs.close()
            with self.assertRaises(StopIteration):
                stream = hub.stream(hub.connect("a", {}), ours)
                for _ in range(10):
                    next(stream)
        self.assertEqual(hub.count, 0)


if __name__ == "__main__":
    unittest.main()
