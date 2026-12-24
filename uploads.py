"""uploads.py — Boards sent by a browser, and the progress made on them.

Each board has a folder named after the hash of its contents, so that uploading it again
comes back to the same progress:

    <root>/<first 32 digits of the SHA-256>/
        main.PcbDoc            under the name it was first uploaded with, made safe
        project.PrjPcb         if one was uploaded with it
        main.popstate.json     its progress, once there is any

Only the boards opened last are kept. Progress files are small, and never deleted.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import struct
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import IO, NamedTuple

MAX_UPLOAD = 256 * 1024 * 1024  # bytes of all files of an upload together
_MAX_SMALL = 16 * 1024 * 1024  # bytes of a project or progress file
KEEP = 10  # boards

SUFFIXES = {"pcb": ".PcbDoc", "prj": ".PrjPcb", "state": ".json"}

_PROJECT = "project.PrjPcb"
_STATE = ".popstate.json"
_STAGING = "incoming-"
_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")  # what an Altium board file starts with
_DEVICES = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?")  # names special to Windows


class Upload(NamedTuple):
    """A stored board, and its project if there is one."""
    id: str
    pcb: Path
    prj: Path | None


class Staged(NamedTuple):
    """Files of an upload not stored yet."""
    name: str  # of the board, made safe
    sha256: str
    files: dict[str, Path]  # by the keys of SUFFIXES


def safe_stem(name: str) -> str:
    """The name of an uploaded board without its folder and extension, fit for a file name."""
    stem = re.split(r"[/\\]", name)[-1]
    stem = stem[:-len(SUFFIXES["pcb"])] if stem.lower().endswith(".pcbdoc") else stem
    stem = re.sub(r"[^\w.() -]", "_", stem)[:80].strip(" .") or "board"
    return f"_{stem}" if _DEVICES.fullmatch(stem) else stem


def _is_whole(path: Path, size: int) -> bool:
    """Whether an OLE file is as long as its table of sectors says. A board that was cut
    short may still open, with parts missing."""
    try:
        with open(path, "rb") as f:
            header = f.read(512)
            shift, = struct.unpack_from("<H", header, 30)
            if shift not in (9, 12):
                return False
            sector = 1 << shift
            entries = sector // 4  # sector numbers in a sector

            def read(number: int) -> tuple[int, ...]:
                f.seek((number + 1) * sector)
                return struct.unpack(f"<{entries}I", f.read(sector))

            end = 0xFFFFFFFA  # this and above are not sector numbers
            tables = list(struct.unpack_from("<109I", header, 76))
            more, = struct.unpack_from("<I", header, 68)
            while more < end and len(tables) * sector < size:
                *listed, more = read(more)
                tables += listed
            tables = [number for number in tables if number < end]
            for i in reversed(range(len(tables))):
                used = [n for n, following in enumerate(read(tables[i])) if following != 0xFFFFFFFF]
                if used:
                    return size > (i * entries + used[-1] + 1) * sector
    except struct.error:
        pass  # a table is missing
    return False


class UploadStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    @contextmanager
    def receive(self, files: Mapping[str, tuple[str, IO[bytes]]]) -> Iterator[Staged]:
        """Check the files of an upload, (name, contents) by the keys of SUFFIXES, and write
        them to a folder that is removed afterwards. ValueError if they won't do."""
        if "pcb" not in files:
            raise ValueError("choose the .PcbDoc file of the board")
        for kind, (name, _stream) in files.items():
            if not name.lower().endswith(SUFFIXES[kind].lower()):
                raise ValueError(f"{name} is not a {SUFFIXES[kind]} file")
        self._root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=_STAGING, dir=self._root))
        try:
            staged = {}
            digest = hashlib.sha256()
            for kind, (name, stream) in files.items():
                staged[kind] = staging / f"file{SUFFIXES[kind]}"
                size = 0
                with open(staged[kind], "wb") as out:
                    while chunk := stream.read(1 << 20):
                        if kind == "pcb":
                            if not size and not chunk.startswith(_OLE_MAGIC):
                                raise ValueError(f"{name} is not an Altium board file")
                            digest.update(chunk)
                        size += len(chunk)
                        if kind != "pcb" and size > _MAX_SMALL:
                            raise ValueError(f"{name} is too large")
                        out.write(chunk)
                if not size:
                    raise ValueError(f"{name} is empty")
            if not _is_whole(staged["pcb"], size=staged["pcb"].stat().st_size):
                raise ValueError(f"{files['pcb'][0]} is damaged or incomplete")
            yield Staged(safe_stem(files["pcb"][0]), digest.hexdigest(), staged)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _folder(self, upload_id: str) -> Path:
        return self._root / upload_id

    def store(self, staged: Staged) -> tuple[Upload, bool]:
        """Move an uploaded board and project to their place. Also returns whether the board
        is new, that is, was not stored already."""
        upload_id = staged.sha256[:32]
        folder = self._folder(upload_id)
        folder.mkdir(exist_ok=True)
        pcb = next(folder.glob("*.PcbDoc"), None)
        new = pcb is None
        if new:
            # Progress of a board that was cleaned up is found by the name it had
            old = next(folder.glob(f"*{_STATE}"), None)
            pcb = folder / f"{old.name[:-len(_STATE)] if old else staged.name}.PcbDoc"
            os.replace(staged.files["pcb"], pcb)
        if "prj" in staged.files:
            os.replace(staged.files["prj"], folder / _PROJECT)
        return self.find(upload_id), new

    def find(self, upload_id: str) -> Upload:
        """A stored board. ValueError if there is none."""
        pcb = None
        if re.fullmatch(r"[0-9a-f]{32}", upload_id):
            pcb = next(self._folder(upload_id).glob("*.PcbDoc"), None)
        if pcb is None:
            raise ValueError("this board is no longer stored here. Upload it again: any "
                             "progress on it was kept")
        prj = pcb.with_name(_PROJECT)
        return Upload(upload_id, pcb, prj if prj.exists() else None)

    def discard(self, upload: Upload) -> None:
        """Remove a board that turned out to be unreadable."""
        for path in (upload.pcb, upload.prj):
            if path is not None:
                path.unlink(missing_ok=True)
        try:
            upload.pcb.parent.rmdir()
        except OSError:
            pass  # it has progress

    def opened(self, upload: Upload) -> None:
        """Note that a board is in use, and remove those that were not for the longest time,
        but not their progress."""
        try:
            os.utime(upload.pcb)
            boards = sorted(self._root.glob("*/*.PcbDoc"), key=lambda p: p.stat().st_mtime,
                            reverse=True)
            for pcb in boards[KEEP:]:
                if not pcb.parent.name.startswith(_STAGING):
                    self.discard(self.find(pcb.parent.name))
            # Left over by a program that was stopped during an upload
            for folder in self._root.glob(f"{_STAGING}*"):
                if folder.stat().st_mtime < time.time() - 24 * 3600:
                    shutil.rmtree(folder, ignore_errors=True)
        except (OSError, ValueError):
            pass  # try again next time
