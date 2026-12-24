"""web_server.py — Flask web server providing browser-based UI.

The server sends the base SVG once; all per-step highlighting (dimming,
side hiding, flip, placed/DNP markers) happens client-side in app.js.

All pages share one session: the board, its variant, the units with what is placed on them,
and the notes. Everything else belongs to a page, including the unit it shows, which it
names in its requests. Each change gets the next revision number and is sent to every page
(live_events.py), so that they stay in step.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import io
import os
import secrets
import threading
import uuid
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, redirect, request, send_file, send_from_directory
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.serving import WSGIRequestHandler

from bom_order import positions
from exports import Export, bom_csv, report_html, sheets_html
from live_events import HEARTBEAT, MAX_CLIENTS, EventHub
from notes import FLAGS, MAX_NOTE, Note, clean, style
from pcb_model import BomEntry, PcbModel, Variant, parse_prjpcb_variants, sibling_project
from population_state import PopulationState, set_aside
from app_paths import app_dir, user_data_dir
from uploads import MAX_UPLOAD, SUFFIXES, UploadStore
from web_access import BoardFolders, allowed_hosts, check_token, is_loopback, links

_MAX_JSON = 1024 * 1024  # bytes of a request other than an upload
# app.js sends this header with an upload. A form on another web page can't, and a script
# there would have to ask this server first, which does not answer such questions.
_UPLOAD_HEADER = ("X-Requested-With", "altium-assembly-tool")

_NO_ACCESS_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Access denied</title>
<style>body { font: 16px/1.5 system-ui, sans-serif; background: #1e1e1e; color: #d4d4d4;
max-width: 30em; margin: 15vh auto; padding: 0 1em; } a { color: #9cdcfe; }</style></head>
<body><h1>Access denied</h1>
<p>Open the complete link that the Altium Assembly Tool printed when it was started. It is a
new one after every start.</p>
<p>If you just did, <a href="/">continue</a>.</p></body></html>
"""


class _RequestHandler(WSGIRequestHandler):
    timeout = 30  # seconds to wait for a client that stopped receiving or sending
    disable_nagle_algorithm = True  # or events wait for the client to acknowledge earlier ones


class WebServer:
    def __init__(self, port: int = 4321, host: str = "127.0.0.1", token: str | None = None,
                 board_folders: Iterable[Path] = (), uploads_dir: Path | None = None,
                 max_clients: int = MAX_CLIENTS, heartbeat: float = HEARTBEAT) -> None:
        """On an address that others can reach, or if a token is given, every client needs
        the token, and can only open boards from board_folders and uploaded ones."""
        self._port = port
        self._host = host
        if token is not None:
            token = check_token(token)
        elif not is_loopback(host):
            token = secrets.token_urlsafe(16)
        self._token: str | None = token
        # Hostnames accepted in the Host header (blocks DNS rebinding).
        self._allowed_hosts: set[str] = allowed_hosts(host)
        self._folders = BoardFolders(board_folders)
        self._uploads = UploadStore(uploads_dir or Path(
            os.environ.get("ALTIUM_ASSEMBLY_UPLOADS") or user_data_dir() / "uploads"))
        self._hub = EventHub(max_clients, heartbeat)
        self._session = uuid.uuid4().hex[:8]  # tells revisions of another run apart
        self._revision = 0  # counts the changes to what the pages share
        self._model: PcbModel | None = None
        # The model's base SVG gzipped, and a hash of it for the ETag; set with _model
        self._svg_gzip = b""
        self._svg_hash = ""
        self._placement = PopulationState()
        self._dnp: frozenset[str] = frozenset()
        self._variants: dict[str, Variant] = {"[No Variations]": Variant()}
        self._active_variant: str = "[No Variations]"
        # The BOM as fitted under the active variant, in designator order. Every row index
        # in a request or reply refers to it, whatever order a page shows the rows in.
        self._bom: list[BomEntry] = []
        self._positions: list[dict[str, int]] = []  # its rows' places in the other orders
        self._variant_note: str = ""  # what the variant substitutes, for the status bar
        self._lock = threading.Lock()  # never held while waiting for a client or a parser
        self._load_lock = threading.RLock()  # one board at a time; taken before _lock
        self._state_path: Path | None = None
        self._load_warning: str | None = None
        self._save_warning: str | None = None  # why the last save failed, None if it didn't
        # The progress was saved for another version of the board, and the user has not
        # said yet what to do about it
        self._board_changed = False
        self._app = self._build_app()

    # ------------------------------------------------------------------ public

    def links(self) -> tuple[str, list[str]]:
        """The address to open on this computer, and those for others on the network."""
        return links(self._host, self._port, self._token)

    def load(self, pcb_path: Path, prj_path: Path | None = None,
             new_state: Path | None = None, client: str = "") -> str:
        """Load PCB and .PrjPcb. Returns board name. prj_path: by default the one next to the
        board, if there is just one that can be read. new_state: a progress file to move next
        to the board and use; one that is there is kept as a backup."""
        with self._load_lock:
            return self._load(pcb_path, prj_path, new_state, client)

    def _load(self, pcb_path: Path, prj_path: Path | None, new_state: Path | None,
              client: str) -> str:
        model = PcbModel.load(pcb_path)
        svg = model.base_svg.encode("utf-8")
        svg_gzip = gzip.compress(svg, compresslevel=6)
        svg_hash = hashlib.sha256(svg).hexdigest()
        variants: dict[str, Variant] = {"[No Variations]": Variant()}
        default_var = "[No Variations]"
        if prj_path:
            default_var, variants = parse_prjpcb_variants(prj_path)
        else:
            sibling = sibling_project(pcb_path)
            try:
                if sibling and self._token is not None:  # it may be a link that leads out
                    sibling = self._folders.check(str(sibling), SUFFIXES["prj"])
                if sibling:
                    default_var, variants = parse_prjpcb_variants(sibling)
            except (OSError, ValueError):
                pass  # like the desktop app, open the board without it
        state_path = pcb_path.with_suffix(".popstate.json")
        with self._lock:
            if new_state:
                if state_path.exists():
                    set_aside(state_path)
                os.replace(new_state, state_path)
            self._model = model
            self._svg_gzip = svg_gzip
            self._svg_hash = svg_hash
            self._variants = variants
            self._active_variant = default_var
            self._placement.clear()
            self._state_path = state_path
            self._load_warning = self._save_warning = None
            if state_path.exists():
                try:
                    self._placement.load(state_path)
                except (OSError, ValueError) as exc:
                    self._load_warning = (
                        f"Could not read {state_path.name}, starting with no progress "
                        f"(the next change replaces it and keeps a backup): {exc}"
                    )
            self._attach_placement()
            self._publish("board", {}, client)
        return model.board_name

    def run(self) -> None:
        import logging
        log = logging.getLogger("werkzeug")
        log.setLevel(logging.ERROR)
        try:
            self._app.run(host=self._host, port=self._port, threaded=True, use_reloader=False,
                          request_handler=_RequestHandler)
        finally:
            self._hub.close()

    # ------------------------------------------------------------------ helpers

    def _activate_variant(self, name: str) -> None:
        variant = self._variants[name]
        self._active_variant = name
        if self._model is not None:
            self._dnp = self._model.dnp_parts(variant)
            self._bom, self._variant_note = self._model.apply_variant(variant)
            self._positions = positions(self._bom)

    def _attach_placement(self) -> None:
        """Check new or just loaded progress against the board, and show its variant."""
        model = self._model
        check = self._placement.attach(model.board_name, model.file_hash, model.designators,
                                       list(self._variants), self._active_variant)
        self._board_changed = check.board_changed
        warnings = [self._load_warning] if self._load_warning else []
        self._load_warning = " ".join(warnings + check.warnings) or None
        self._activate_variant(check.variant)

    def _publish(self, event: str, data: dict, client: str) -> None:
        """Count a change and tell every page. client: the one that made it."""
        self._revision += 1
        self._hub.publish(event, {**data, "revision": self._revision, "board": self._svg_hash,
                                  "client": client})

    def _page_mismatch(self, data: dict, variant: bool = True) -> dict | None:
        """Refusal if a request comes from a page that has not caught up yet with another
        board or variant, whose rows are not these, or with its unit being deleted."""
        error = None
        if data.get("board", self._svg_hash) != self._svg_hash:
            error = "another board was opened"
        elif variant and data.get("variant", self._active_variant) != self._active_variant:
            error = f"the variant is now {self._active_variant}"
        elif "unit" in data and not self._placement.has_unit(data["unit"]):
            error = "this unit no longer exists"
        return error and self._behind(error)

    @staticmethod
    def _behind(error: str) -> dict:
        """Refusal that makes the page catch up."""
        return {"ok": False, "error": error, "resync": True}

    def _units_dict(self) -> dict:
        """The units and their progress; part of every reply and event that can change them."""
        parts = [d for entry in self._bom for d in entry.designators]
        return {
            "units": [u._asdict() for u in self._placement.progress(parts, self._dnp)],
            "units_total": len(parts),
        }

    def _notes_dict(self, unit: str) -> dict:
        """The notes on the parts of a unit, and on the rows of the BOM; part of every reply
        and event that can change them."""
        lines = self._placement.line_notes
        return {
            "part_notes": {d: self._note_dict(n)
                           for d, n in self._placement.unit_notes(unit).items()},
            "line_notes": {self._row_key(e): self._note_dict(lines[e.key])
                           for e in self._bom if e.key in lines},
        }

    @staticmethod
    def _note_dict(note: Note) -> dict:
        return {"flag": note.flag, "text": note.text}

    @staticmethod
    def _row_key(entry: BomEntry) -> str:
        """Identifies a part type to the page, in any variant."""
        return "\x1f".join(entry.key)

    def _build_dict(self, unit: str) -> dict:
        """Everything that depends on the active variant and the unit a page shows."""
        placed = self._placement.unit_placed(unit)
        return {
            "board": self._svg_hash,
            "revision": self._revision,
            "load_warning": self._warning_text(),
            "board_changed": self._board_changed,
            "active_variant": self._active_variant,
            "variant_note": self._variant_note,
            "dnp": list(self._dnp),
            "placed": list(placed),
            "bom": [self._bom_row_dict(i, e, placed, self._dnp)
                    for i, e in enumerate(self._bom)],
            **self._units_dict(),
            "active_unit": unit,
            **self._notes_dict(unit),
        }

    def _bom_row_dict(self, idx: int, entry, placed: frozenset[str], dnp: frozenset[str]) -> dict:
        visible = entry.designators
        top_refs = entry.top_refs
        bot_refs = entry.bot_refs
        effective = placed | dnp
        placed_count = sum(1 for d in visible if d in effective)
        all_done = bool(visible) and all(d in effective for d in visible)
        top_done = bool(top_refs) and all(d in effective for d in top_refs)
        bot_done = bool(bot_refs) and all(d in effective for d in bot_refs)
        return {
            "index": idx,
            "positions": self._positions[idx],
            "comment": entry.comment,
            "description": entry.description,
            "part_number": entry.part_number,
            "footprint": entry.footprint,
            "extra_text": entry.extra_text,
            "quantity": len(visible),
            "designators": visible,
            "top_refs": top_refs,
            "bot_refs": bot_refs,
            "placed_count": placed_count,
            "to_place_count": len(visible) - placed_count,
            "all_done": all_done,
            "top_done": top_done,
            "bot_done": bot_done,
            "key": self._row_key(entry),
            "variant_badge": entry.variant_badge,
            "variant_note": entry.variant_note,
            "substitutes": {
                d: {"details": s.details, "footprint_note": s.footprint_note}
                for d, s in entry.substitutes.items()
            },
        }

    def _place(self, designators: list[str], now_placed: bool, data: dict) -> dict:
        """Set parts placed/unplaced on the unit of a request. Returns the reply."""
        unit = data.get("unit", self._placement.active_unit)
        self._placement.select_unit(unit)
        placed = self._placement.placed
        changed = [d for d in dict.fromkeys(designators) if (d in placed) != now_placed]
        self._placement.set_placed(changed, now_placed)
        warning = self._save_placement() if self._placement.is_modified else None
        placed = self._placement.placed
        change = {
            "unit": unit,
            "designators": changed,
            "now_placed": now_placed,
            "bom_rows": [self._bom_row_dict(i, e, placed, self._dnp)
                         for i, e in enumerate(self._bom)
                         if not set(designators).isdisjoint(e.designators)],
            **self._units_dict(),
        }
        if changed:
            self._publish("placement", change, self._client(data))
        return {"ok": True, **change, "active_unit": unit, "revision": self._revision,
                "warning": warning}

    @staticmethod
    def _client(data: dict) -> str:
        """What the page that sent a request calls itself, to know its own changes by."""
        return str(data.get("client", ""))[:64]

    def _save_placement(self) -> str | None:
        """Save progress after a change. Returns a warning if that failed, else None."""
        warning = self._write_placement()
        if warning != self._save_warning:
            self._save_warning = warning
            self._hub.publish("saved", {"warning": warning})
        return warning

    def _write_placement(self) -> str | None:
        if self._state_path:
            try:
                self._placement.save(self._state_path)
                if not self._board_changed:  # else it is still the other board's progress
                    self._load_warning = None  # the file is now as it should be
            except OSError as exc:
                return f"Progress NOT saved: {exc}"
        return None

    def _warning_text(self) -> str | None:
        """Everything that went wrong loading the current board, or None."""
        warnings = list(self._model.warnings) if self._model else []
        if self._load_warning:
            warnings.append(self._load_warning)
        return "; ".join(warnings) or None

    def _host_allowed(self, host: str) -> bool:
        try:
            parts = urlsplit(f"//{host}")
            # Browsers leave the port out of the Host header when it is 80
            return parts.hostname in self._allowed_hosts and (parts.port or 80) == self._port
        except ValueError:
            return False

    def _build_app(self) -> Flask:
        web_dir = app_dir() / "web"
        # static_folder/static_url_path tell Flask to serve web/ at /static/
        app = Flask(__name__, static_folder=str(web_dir), static_url_path="/static")
        app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD
        cookie = f"assembly_tool_{self._port}"  # cookies are shared by the ports of a host

        def has_token(given: str) -> bool:
            return hmac.compare_digest(given.encode("utf-8", "replace"), self._token.encode())

        @app.before_request
        def reject_untrusted():
            """Keep other web pages in the user's browser away from this server."""
            def refuse(status: int, error: str):
                return jsonify({"ok": False, "error": error}), status

            host = request.headers.get("Host", "")
            if not self._host_allowed(host):
                return refuse(403, "Host not allowed")
            origin = request.headers.get("Origin")
            if origin is not None and origin != f"http://{host}":
                return refuse(403, "Cross-origin request refused")
            if self._token is not None:
                if request.path == "/" and "token" in request.args:
                    if has_token(request.args["token"]):
                        # From here on the cookie does, and the link leaves the address bar
                        response = redirect("/")
                        response.set_cookie(cookie, self._token, httponly=True,
                                            samesite="Strict")
                        response.headers["Cache-Control"] = "no-store"
                        return response
                    return _NO_ACCESS_PAGE, 403
                if not has_token(request.cookies.get(cookie, "")):
                    if request.path.startswith("/api/"):
                        return refuse(403, "Access denied")
                    return _NO_ACCESS_PAGE, 403
            if request.method == "POST" and request.endpoint == "api_upload":
                name, value = _UPLOAD_HEADER
                if request.headers.get(name) != value:
                    return refuse(403, "Cross-origin request refused")
                if request.mimetype != "multipart/form-data":
                    return refuse(415, "Content-Type must be multipart/form-data")
                if request.content_length is None:
                    return refuse(411, "Content-Length is needed")
            elif request.method == "POST":
                # A JSON content type cannot be sent cross-origin without a preflight
                if request.mimetype != "application/json":
                    return refuse(415, "Content-Type must be application/json")
                if (request.content_length or 0) > _MAX_JSON:
                    return refuse(413, "Request too large")
                if (request.content_length is None  # of unknown size, so not even read
                        or not isinstance(request.get_json(silent=True), dict)):
                    return refuse(400, "Body must be a JSON object")
            return None

        @app.route("/")
        def index():
            return send_from_directory(str(web_dir), "index.html")

        @app.route("/favicon.svg")
        def favicon():
            return send_from_directory(str(app_dir() / "assets"), "icon.svg")

        @app.route("/api/events")
        def api_events():
            """The changes made by any page, as they happen (Server-Sent Events). After
            "hello", which says what to expect the page to know, come "placement", "notes" and
            "units" with the new state of what changed, "build" (another variant, or progress)
            and "board", after which the page fetches /api/data. Those have a revision number,
            and a page that misses one fetches /api/data as well. "clients", "saved" and
            "ping" have none."""
            # Another web page could take up the streams, even if it can't read them
            if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
                return jsonify({"ok": False, "error": "Cross-origin request refused"}), 403
            name = request.args.get("client", "")[:64] or uuid.uuid4().hex
            with self._lock:  # so that no change falls between the revision and the stream
                client = self._hub.connect(name, {"session": self._session,
                                                  "revision": self._revision})
            if client is None:
                body = f'event: full\ndata: {{"max": {self._hub.max_clients}}}\n\n'
            else:
                body = self._hub.stream(client, request.environ.get("werkzeug.socket"))
            response = Response(body, mimetype="text/event-stream",
                                headers={"Cache-Control": "no-store"})
            if client is not None:
                response.call_on_close(lambda: self._hub.disconnect(client))
            return response

        @app.route("/api/data")
        def api_data():
            """Everything a page shows. unit: the one it is on, if that still exists."""
            with self._lock:
                model = self._model
                shared = {"session": self._session, "revision": self._revision,
                          "save_warning": self._save_warning}
                if model is None:
                    return jsonify({"loaded": False, **shared})
                unit = request.args.get("unit")
                if not self._placement.has_unit(unit):
                    unit = self._placement.active_unit
                bounds = {k: list(v) for k, v in model.component_bounds.items()}
                in_bom = {d for entry in model.bom for d in entry.designators}
                return jsonify({
                    "loaded": True,
                    "board_name": model.board_name,
                    **shared,
                    **self._build_dict(unit),
                    "bounds": bounds,
                    # The extent of each part, where several share a designator
                    "instances": {d: boxes for d in bounds
                                  if len(boxes := model.instance_bounds(d)) > 1},
                    # Side of the parts that are not in the BOM (null: not known)
                    "other_sides": {d: model.designator_side(d) for d in bounds
                                    if d not in in_bom},
                    "variants": list(self._variants.keys()),
                    "viewbox": list(model.viewbox),
                    # Looks of the note markers: the plain one, then each flag's by severity
                    "note_styles": [{"flag": flag, **style(flag)._asdict()}
                                    for flag in ("", *FLAGS)],
                    "note_scale": model.note_scale,
                    "max_note": MAX_NOTE,
                    "warning": self._warning_text(),
                    # Designators hidden when viewing each side
                    "hidden": {
                        "TOP": sorted(model.hidden_designators_for_side("TOP")),
                        "BOTTOM": sorted(model.hidden_designators_for_side("BOTTOM")),
                    },
                })

        @app.route("/api/set_variant", methods=["POST"])
        def api_set_variant():
            data = request.json
            var_name = str(data.get("variant", ""))
            with self._lock:
                if self._model is None:
                    return jsonify({"ok": False})
                behind = self._page_mismatch(data, variant=False)
                if behind:
                    return jsonify(behind)
                unit = data.get("unit", self._placement.active_unit)
                warning = None
                if var_name in self._variants and var_name != self._active_variant:
                    self._activate_variant(var_name)
                    self._placement.set_variant(var_name)
                    if self._placement.is_modified:  # not before a build has begun
                        warning = self._save_placement()
                    self._publish("build", {}, self._client(data))
                return jsonify({"ok": True, **self._build_dict(unit), "warning": warning})

        def change_units(change: Callable[[dict], None], shared: bool = True):
            """Reply to a request to change the units: `change` does it, or raises
            ValueError if it can't be done. shared: whether it concerns other pages."""
            data = request.json
            if not all(isinstance(data.get(key, ""), str) for key in ("id", "label")):
                return jsonify({"ok": False, "error": "Invalid field type"}), 400
            with self._lock:
                if self._model is None:
                    return jsonify({"ok": False, "error": "no model"})
                behind = self._page_mismatch(data, variant=False)
                if behind:
                    return jsonify(behind)
                try:
                    if "unit" in data:
                        self._placement.select_unit(data["unit"])
                    change(data)
                except ValueError as exc:
                    return jsonify({"ok": False, "error": str(exc)})
                warning = self._save_placement()
                if shared:
                    self._publish("units", self._units_dict(), self._client(data))
                return jsonify({"ok": True, **self._build_dict(self._placement.active_unit),
                                "warning": warning})

        @app.route("/api/units")
        def api_units():
            with self._lock:
                if self._model is None:
                    return jsonify({"ok": False, "error": "no model"})
                return jsonify({"ok": True, **self._units_dict(),
                                "active_unit": self._placement.active_unit})

        @app.route("/api/units/add", methods=["POST"])
        def api_units_add():
            """Add an empty unit, called "Unit N" if no label is given, and select it."""
            return change_units(lambda data: self._placement.add_unit(data.get("label")))

        @app.route("/api/units/rename", methods=["POST"])
        def api_units_rename():
            return change_units(lambda data: self._placement.rename_unit(
                data.get("id", ""), data.get("label", "")))

        @app.route("/api/units/delete", methods=["POST"])
        def api_units_delete():
            return change_units(lambda data: self._placement.delete_unit(data.get("id", "")))

        @app.route("/api/units/select", methods=["POST"])
        def api_units_select():
            """Show another unit. Other pages stay on theirs; the progress file, and pages
            opened later, start with the unit used last."""
            return change_units(lambda data: self._placement.select_unit(data.get("id", "")),
                                shared=False)

        @app.route("/api/board_changed", methods=["POST"])
        def api_board_changed():
            """The user's answer to progress saved for another version of the board:
            use it for this one, or start fresh and keep the old file as a backup."""
            data = request.json
            fresh = data.get("fresh")
            if not isinstance(fresh, bool):
                return jsonify({"ok": False, "error": "Invalid field type"}), 400
            with self._lock:
                model = self._model
                if model is None or not self._board_changed:
                    return jsonify(self._behind("already answered"))
                behind = self._page_mismatch(data, variant=False)
                if behind:
                    return jsonify(behind)
                backup = warning = None
                if fresh:
                    try:
                        if self._state_path.exists():
                            backup = set_aside(self._state_path).name
                    except OSError as exc:
                        return jsonify({"ok": False, "error": f"Could not keep the old file: {exc}"})
                    self._placement.clear()
                    self._load_warning = None
                    self._attach_placement()
                else:
                    self._board_changed = False
                    self._placement.set_board(model.board_name, model.file_hash)
                    warning = self._save_placement()
                self._publish("build", {}, self._client(data))
                unit = data.get("unit")
                if not self._placement.has_unit(unit):  # started fresh
                    unit = self._placement.active_unit
                return jsonify({"ok": True, **self._build_dict(unit),
                                "backup": backup, "warning": warning})

        @app.route("/api/svg")
        def api_svg():
            with self._lock:
                model = self._model
                if model is None:
                    return ("No model loaded", 503)
                svg_gzip, etag = self._svg_gzip, self._svg_hash
            headers = {
                "Content-Type": "image/svg+xml; charset=utf-8",
                "Vary": "Accept-Encoding",
                # The URL is the same for every board, so always revalidate by ETag
                "Cache-Control": "no-cache",
            }
            if request.accept_encodings.quality("gzip") > 0:
                headers["Content-Encoding"] = "gzip"
                etag += "-gzip"  # a strong ETag must differ per encoding
                response = Response(svg_gzip, headers=headers)
            else:
                response = Response(model.base_svg, headers=headers)
            response.set_etag(etag)
            return response.make_conditional(request)  # 304 if the browser has it

        def row_list(name: str) -> list[int] | None:
            """BOM row indexes in the query string ("3,0,1"), or None if it has none."""
            text = request.args.get(name)
            return None if text is None else [int(i) for i in text.split(",") if i]

        @app.route("/api/export/<kind>")
        def api_export(kind: str):
            """Download a file. order: every row in the order the page shows them; shown:
            those to include (all by default); skip_complete=1: not the completed ones."""
            kinds = {
                "bom": ("BOM.csv", "text/csv", bom_csv),
                "report": ("progress.html", "text/html", lambda ex, _rows: report_html(ex)),
                "sheets": ("assembly.html", "text/html", sheets_html),
            }
            if kind not in kinds:
                return jsonify({"ok": False, "error": "no such export"}), 404
            name, mimetype, make = kinds[kind]
            try:
                order, shown = row_list("order"), row_list("shown")
            except ValueError:
                return jsonify({"ok": False, "error": "Invalid row list"}), 400
            with self._lock:
                if self._model is None:
                    return jsonify({"ok": False, "error": "no model"}), 409
                behind = self._page_mismatch(request.args)
                every = range(len(self._bom))
                if order is None:
                    order = list(every)
                elif sorted(order) != list(every):
                    behind = behind or self._behind("the BOM has changed")
                if behind:
                    return jsonify(behind), 409
                export = Export.of(self._model, self._active_variant,
                                   [self._bom[i] for i in order], self._dnp, self._placement,
                                   request.args.get("unit"))
            wanted = None if shown is None else set(shown)
            rows = export.rows(
                None if wanted is None else {n for n, i in enumerate(order) if i in wanted},
                request.args.get("skip_complete") == "1",
            )
            if not rows and kind != "report":
                return jsonify({"ok": False,
                                "error": "no BOM rows are left by the Export options"}), 409
            content = make(export, rows)
            if isinstance(content, str):
                content = content.encode("utf-8")
            response = send_file(io.BytesIO(content), mimetype=mimetype, as_attachment=True,
                                 download_name=export.file_name(name))
            response.headers["Cache-Control"] = "no-store"
            return response

        @app.route("/api/progress")
        def api_progress():
            """Download the progress file, to carry on elsewhere."""
            with self._lock:
                if self._model is None:
                    return jsonify({"ok": False, "error": "no model"}), 409
                text = self._placement.to_json()
                name = Path(self._model.board_name).with_suffix(".popstate.json").name
            response = send_file(io.BytesIO(text.encode("utf-8")), mimetype="application/json",
                                 as_attachment=True, download_name=name)
            response.headers["Cache-Control"] = "no-store"
            return response

        @app.route("/api/toggle", methods=["POST"])
        def api_toggle():
            """Set a part placed or unplaced, or to the other of the two if "placed" is left
            out."""
            data = request.json
            now_placed = data.get("placed")
            desig = data.get("designator", "")
            step = data.get("step", -1)
            side = data.get("side", "TOP")
            if not (isinstance(desig, str) and isinstance(step, int) and isinstance(side, str)
                    and (now_placed is None or isinstance(now_placed, bool))):
                return jsonify({"ok": False, "error": "Invalid field type"}), 400
            side = side.upper()
            with self._lock:
                model = self._model
                if model is None or not desig:
                    return jsonify({"ok": False, "error": "no model"})
                behind = self._page_mismatch(data)
                if behind:
                    return jsonify(behind)
                hidden = model.hidden_designators_for_side(side)
                if desig in hidden:
                    return jsonify({"ok": False, "error": "wrong side"})
                if 0 <= step < len(self._bom):
                    entry = self._bom[step]
                    if desig not in entry.designators:
                        return jsonify({"ok": False, "error": "not in current step"})
                if now_placed is None:
                    unit = data.get("unit", self._placement.active_unit)
                    now_placed = desig not in self._placement.unit_placed(unit)
                if now_placed and not any(desig in entry.designators for entry in self._bom):
                    return jsonify({"ok": False, "error": "not in the BOM"})
                reply = self._place([desig], now_placed, data)
                return jsonify({**reply, "designator": desig,
                                "bom_row": next(iter(reply["bom_rows"]), None)})

        @app.route("/api/set_placed", methods=["POST"])
        def api_set_placed():
            """Set several parts placed/unplaced as one change: all of them or none."""
            data = request.json
            desigs = data.get("designators")
            now_placed = data.get("placed")
            step = data.get("step", -1)
            side = data.get("side", "TOP")
            if not (isinstance(desigs, list) and all(isinstance(d, str) for d in desigs)
                    and isinstance(now_placed, bool)
                    and isinstance(step, int) and isinstance(side, str)):
                return jsonify({"ok": False, "error": "Invalid field type"}), 400
            side = side.upper()
            wanted = set(desigs)
            with self._lock:
                model = self._model
                if model is None:
                    return jsonify({"ok": False, "error": "no model"})
                if not wanted:
                    return jsonify({"ok": False, "error": "no designators"})
                behind = self._page_mismatch(data)
                if behind:
                    return jsonify(behind)
                if wanted & model.hidden_designators_for_side(side):
                    return jsonify({"ok": False, "error": "wrong side"})
                if 0 <= step < len(self._bom):
                    if not wanted.issubset(self._bom[step].designators):
                        return jsonify({"ok": False, "error": "not in current step"})
                elif not wanted.issubset(d for e in self._bom for d in e.designators):
                    return jsonify({"ok": False, "error": "not in the BOM"})
                return jsonify(self._place(desigs, now_placed, data))

        @app.route("/api/note/<scope>", methods=["POST"])
        def api_note(scope: str):
            """Set the flag and text of the note on a part of the active unit (scope "part",
            by "designator") or on a BOM row ("line", by its "key"). Both empty clears it.
            was: the flag and text that the user has seen. If the note is not like that any
            more, someone else changed it: it is left alone, and the reply has it."""
            subjects = {"part": "designator", "line": "key"}
            if scope not in subjects:
                return jsonify({"ok": False, "error": "no such note"}), 404
            data = request.json
            subject, flag, text = (data.get(k) for k in (subjects[scope], "flag", "text"))
            was = data.get("was")
            if not (all(isinstance(value, str) for value in (subject, flag, text))
                    and (was is None or isinstance(was, dict))):
                return jsonify({"ok": False, "error": "Invalid field type"}), 400
            with self._lock:
                model = self._model
                if model is None:
                    return jsonify({"ok": False, "error": "no model"})
                behind = self._page_mismatch(data)
                if behind:
                    return jsonify(behind)
                state = self._placement
                unit = data.get("unit", state.active_unit)
                state.select_unit(unit)
                try:
                    if scope == "part":
                        if subject not in model.designators:
                            raise ValueError("not on this board")
                        old = state.part_notes.get(subject, Note())
                        change = partial(state.set_part_note, subject)
                    else:
                        key = next((e.key for e in self._bom if self._row_key(e) == subject), None)
                        if key is None:
                            raise ValueError("not in the BOM")
                        old = state.line_notes.get(key, Note())
                        change = partial(state.set_line_note, key)
                    if (was is not None and self._note_dict(old) != was
                            and (old.flag, old.text) != (flag, clean(text))):
                        return jsonify({"ok": False, "error": "it was changed elsewhere",
                                        "conflict": self._note_dict(old)})
                    change(flag, text)
                except ValueError as exc:
                    return jsonify({"ok": False, "error": str(exc)})
                warning = self._save_placement() if state.is_modified else None
                now = {"unit": unit, **self._notes_dict(unit), **self._units_dict()}
                if (old.flag, old.text) != (flag, clean(text)):
                    self._publish("notes", now, self._client(data))
                return jsonify({"ok": True, **now, "active_unit": unit,
                                "revision": self._revision, "warning": warning})

        @app.route("/api/boards")
        def api_boards():
            """What the load dialog offers."""
            return jsonify({
                "boards": self._folders.boards(),
                "paths": self._token is None,  # whether any path may be typed
                "max_upload": MAX_UPLOAD,
            })

        def opened(board_name: str, **more):
            with self._lock:
                return jsonify({"ok": True, "board_name": board_name,
                                "warning": self._warning_text(), **more})

        @app.route("/api/load", methods=["POST"])
        def api_load():
            """Open a board by its path on this computer, or by the "upload" id of one that
            was uploaded."""
            data = request.json
            client = self._client(data)
            pcb_path = str(data.get("pcb_path") or "").strip()
            prj_path = str(data.get("prj_path") or "").strip() or None
            try:
                if "upload" in data:
                    with self._load_lock:
                        upload = self._uploads.find(str(data["upload"]))
                        board_name = self.load(upload.pcb, upload.prj, client=client)
                        self._uploads.opened(upload)
                    return opened(board_name)
                if not pcb_path:
                    return jsonify({"ok": False, "error": "No path provided"})
                pcb, prj = Path(pcb_path), Path(prj_path) if prj_path else None
                if self._token is not None:
                    pcb = self._folders.check(pcb_path, SUFFIXES["pcb"])
                    prj = self._folders.check(prj_path, SUFFIXES["prj"]) if prj_path else None
                return opened(self.load(pcb, prj, client=client))
            except FileNotFoundError as exc:
                return jsonify({"ok": False, "error": str(exc)})
            except Exception as exc:
                return jsonify({"ok": False, "error": f"Load error: {exc}"})

        @app.route("/api/upload", methods=["POST"], endpoint="api_upload")
        def api_upload():
            """Open a board sent by the browser: "pcb", and optionally "prj" and "state" (a
            progress file to carry on from). See uploads.py."""
            def refuse(status: int, error: str):
                return jsonify({"ok": False, "error": error}), status

            try:
                files = {kind: (request.files[kind].filename or "", request.files[kind].stream)
                         for kind in SUFFIXES if kind in request.files}
                client = self._client(request.form)
                with self._uploads.receive(files) as staged:
                    state = staged.files.get("state")
                    # Before anything is stored
                    if "prj" in staged.files:
                        parse_prjpcb_variants(staged.files["prj"])
                    if state:
                        try:
                            PopulationState().load(state)
                        except (ValueError, RecursionError) as exc:
                            raise ValueError(f"the progress file can't be used: {exc}") from exc
                    with self._load_lock:
                        upload, new = self._uploads.store(staged)
                        resumed = (state is None
                                   and upload.pcb.with_suffix(".popstate.json").exists())
                        try:
                            board_name = self.load(upload.pcb, upload.prj, state, client)
                        except Exception:
                            if new:
                                self._uploads.discard(upload)
                            raise
                        self._uploads.opened(upload)
                return opened(board_name, upload=upload.id, resumed=resumed)
            except RequestEntityTooLarge:
                return refuse(413, f"the files are larger than {MAX_UPLOAD >> 20} MB")
            except ValueError as exc:
                return refuse(400, str(exc))
            except OSError as exc:
                return refuse(500, f"the files could not be stored: {exc.strerror or exc}")
            except Exception as exc:
                return refuse(400, f"the board could not be read: {exc}")

        return app
