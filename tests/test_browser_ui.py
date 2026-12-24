"""The page of browser mode (web/), in a headless Chrome or Edge. Skipped without one."""
from __future__ import annotations

import json
import threading
import unittest

import support
from chrome import Browser, Page, find_browser
from fixtures import BoardLoader, board_bytes, write_board, write_project

if support.HAS_FLASK:
    from flask import Flask
    from werkzeug.serving import make_server

    from web_server import WebServer, _RequestHandler

BROWSER = find_browser()
HOSTILE = "<img src=x onerror=window.hacked=1>"


@unittest.skipUnless(support.HAS_FLASK, "Flask is not installed")
@unittest.skipUnless(BROWSER, "no Chrome or Edge found: set AAT_CHROME to the path of one")
class PageTest(support.TempDirTest):
    browser: Browser

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.browser = Browser(BROWSER)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        patch = BoardLoader().patch()
        patch.start()
        self.addCleanup(patch.stop)
        write_project(self.dir, current="Full")
        self.board = write_board(self.dir)
        # The port has to be known first: it is part of the addresses the server accepts
        self.http = make_server("127.0.0.1", 0, Flask("none"), threaded=True,
                                request_handler=_RequestHandler)
        self.http.log = self.http.RequestHandlerClass.log = lambda *_args: None
        self.http.daemon_threads = True
        self.server = WebServer(self.http.server_port, uploads_dir=self.dir / "uploads")
        self.http.app = self.server._app
        thread = threading.Thread(target=self.http.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.stop_server)
        self.pages: list[Page] = []

    def stop_server(self) -> None:
        self.server._hub.close()
        self.http.shutdown()
        self.http.server_close()

    def tearDown(self):
        for page in self.pages:
            self.assertEqual(page.errors, [])

    def page(self) -> Page:
        page = self.browser.new_page()
        self.addCleanup(page.close)
        self.addCleanup(page.call, "Page.navigate", url="about:blank")  # ends its event stream
        page.open(f"http://127.0.0.1:{self.http.server_port}/")
        page.wait("document.readyState === 'complete' && typeof live === 'object'"
                  " && live.state === 'live'")
        self.pages.append(page)
        return page

    def loaded_page(self) -> Page:
        if self.server._model is None:
            self.server.load(self.board)
        page = self.page()
        page.wait("state.loaded && compElems.size > 0")
        return page

    # What a page shows
    ROWS = "[...bomBody.children].filter(tr => tr.offsetParent).map(tr => tr.children[4].firstChild.textContent)"

    @staticmethod
    def placed(page: Page) -> set[str]:
        return set(page.js("placementQueue.then(() => [...state.placed])"))

    @staticmethod
    def highlighted(page: Page) -> dict[str, str]:
        """The parts highlighted on the board, with the colour of their second pad."""
        return page.js("""Object.fromEntries([...compElems].filter(([, els]) =>
            els[0].classList.contains('comp-active') && !els[0].classList.contains('comp-hidden'))
            .map(([d, els]) => [d, els.find(el => el.dataset.padDesignator === '2').getAttribute('fill')]))""")

    @staticmethod
    def middle(page: Page, designator: str) -> list[float]:
        return page.js(f"""(() => {{ const boxes = compElems.get('{designator}')
            .filter(el => el.dataset.padDesignator).map(el => el.getBoundingClientRect());
            return [boxes[0].left + 2, boxes[0].top + 2]; }})()""")


class Bom(PageTest):
    def test_rows_steps_and_placing(self):
        page = self.loaded_page()
        self.assertEqual(page.js(self.ROWS)[1:5],
                         ["LED green 0603", "(No Comment)", "(No Comment)", "10k"])
        page.js("bomBody.children[4].click()")
        self.assertEqual(self.highlighted(page), {"R1": "#56B4E9", "R2": "#56B4E9"})
        page.key(" ")
        self.assertEqual(self.placed(page), {"R1", "R2"})
        self.assertEqual(page.js("state.step"), 5)
        page.key("z", ctrl=True)
        self.assertEqual((self.placed(page), page.js("state.step")), (set(), 4))
        page.key("y", ctrl=True)
        self.assertEqual(self.placed(page), {"R1", "R2"})
        self.assertEqual(self.server._placement.placed, {"R1", "R2"})
        page.key("ArrowDown")
        self.assertEqual(page.js("state.step"), 6)

    def test_every_order_works_on_the_right_row(self):
        page = self.loaded_page()
        page.js("""(() => { const box = document.getElementById('bom-order'); box.value = 'name';
                   box.dispatchEvent(new Event('change')); })()""")
        page.wait(f"{self.ROWS}[0] === '1k'")
        self.assertEqual(page.js(self.ROWS)[1], "10k")
        page.js("bomBody.children[0].click()")
        page.js("placeRow()")
        self.assertEqual(self.placed(page), {"R3"})

    def test_search(self):
        page = self.loaded_page()
        page.js("searchInput.focus()")
        page.type("10k")
        page.wait(f"{self.ROWS}.length === 1")
        self.assertEqual(self.highlighted(page), {"R1": "#CC79A7", "R2": "#CC79A7"})
        page.key(" ")
        page.key("n")
        self.assertEqual((page.js("searchInput.value"), self.placed(page)), ("10k n", set()))

    def test_nothing_from_the_design_becomes_markup(self):
        self.board.write_bytes(board_bytes(rename={"D1": HOSTILE}))
        page = self.loaded_page()
        page.js("bomBody.children[1].click()")
        page.js(f"identify({json.dumps(HOSTILE)}, 0, 0)")
        self.assertTrue(page.js(f"bomBody.textContent.includes({json.dumps(HOSTILE)})"))
        self.assertEqual(page.js("document.querySelectorAll('img').length"), 0)
        self.assertIsNone(page.js("window.hacked"))

    def test_variant(self):
        page = self.loaded_page()
        page.js("""(() => { variantSelect.value = 'Low cost';
                   variantSelect.dispatchEvent(new Event('change')); })()""")
        page.wait("state.variant === 'Low cost'")
        self.assertIn("ALT", page.js("bomBody.textContent"))
        page.js("toggleDnpView()")
        self.assertEqual(set(self.highlighted(page)), {"C2", "R3"})


class Board(PageTest):
    def test_double_click_and_details(self):
        page = self.loaded_page()
        page.click(*self.middle(page, "U1"))
        page.wait("!document.getElementById('details-card').classList.contains('hidden')")
        self.assertEqual(page.js("document.getElementById('details-name').textContent"), "MCU")
        page.click(*self.middle(page, "U1"), count=2)
        page.wait("state.placed.has('U1')")
        self.assertIn("Placed", page.js("document.getElementById('details-status').textContent"))
        page.key("Escape")
        self.assertTrue(page.js("document.getElementById('details-card').classList.contains('hidden')"))

    def test_bottom_side(self):
        page = self.loaded_page()
        page.js("document.getElementById('btn-bot').click()")
        page.js("bomBody.children[0].click()")
        self.assertEqual(set(self.highlighted(page)), {"C3"})
        page.js("placeRow()")
        self.assertEqual(self.placed(page), {"C3"})

    def test_a_resize_or_change_keeps_the_zoom(self):
        page = self.loaded_page()
        page.js("bomBody.children[5].click()")
        page.js("fitSelection()")
        before = page.js("view.scale")
        page.js("placeRow()")
        self.placed(page)
        self.assertEqual(page.js("view.scale"), before)


class Together(PageTest):
    def test_pages_stay_in_step(self):
        first, second = self.loaded_page(), self.loaded_page()
        first.js("bomBody.children[4].click()")
        first.js("placeRow()")
        second.wait("state.placed.has('R1') && state.placed.has('R2')")
        self.assertEqual(second.js("bomBody.children[4].children[2].textContent"), "2")
        self.assertEqual(second.js("state.step"), -1)  # what it looks at is its own business
        second.js("bomBody.children[5].click()")
        second.js("placeRow()")
        first.wait("state.placed.has('R3')")
        first.js("undoToggle()")
        second.wait("!state.placed.has('R1')")
        self.assertEqual(self.placed(second), {"R3"})

    def test_a_note_changed_by_someone_else(self):
        first, second = self.loaded_page(), self.loaded_page()
        for page, text in ((first, "mine"), (second, "yours")):
            page.js("editPartNote('R1')")
            page.type(text)
        first.key("Enter", shift=True)
        first.type("n 0")
        first.key("Enter")
        first.wait("!noteDialog.open")
        self.assertEqual(self.server._placement.part_notes["R1"].text, "mine\nn 0")
        second.wait("noteError.textContent.includes('mine')")
        second.key("Enter")
        second.wait("noteError.textContent.startsWith('Not saved')")
        second.key("Enter")
        first.wait("(state.partNotes.R1 || {}).text === 'yours'")
        self.assertEqual((self.placed(first), first.js("state.step")), (set(), -1))

    def test_another_board_for_everyone(self):
        page = self.loaded_page()
        other = self.dir / "other"
        other.mkdir()
        self.server.load(write_board(other, "second", leave_out=["U1"]))
        page.wait("boardNameEl.textContent === 'second.PcbDoc' && !compElems.has('U1')"
                  " && compElems.size > 0")

    def test_without_the_server_nothing_can_be_changed(self):
        page = self.loaded_page()
        self.stop_server()
        page.wait("live.state === 'lost'")
        self.assertFalse(page.js("document.getElementById('offline').classList.contains('hidden')"))
        page.js("bomBody.children[4].click()")
        page.js("placeRow()")
        self.assertEqual(self.placed(page), set())
        self.assertIn("not connected", page.js("statusbar.textContent"))


class Opening(PageTest):
    def test_by_path(self):
        page = self.page()
        page.js(f"pcbPathInput.value = {json.dumps(str(self.board))}")
        page.js("doLoad()")
        page.wait("state.loaded && compElems.size > 0")
        self.assertEqual(page.js("[...variantSelect.options].length"), 3)  # project beside it

    def test_upload(self):
        page = self.page()
        content = json.dumps(list(board_bytes()))
        page.js(f"chooseFiles([new File([new Uint8Array({content})], 'mine.PcbDoc')])")
        page.js("doLoad()")
        page.wait("state.loaded && compElems.size > 0")
        self.assertEqual(page.js("boardNameEl.textContent"), "mine.PcbDoc")
        self.assertTrue(list((self.dir / "uploads").glob("*/mine.PcbDoc")))


if __name__ == "__main__":
    unittest.main()
