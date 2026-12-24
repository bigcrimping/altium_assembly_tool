"""fixtures.py — A made-up board, its files and its project. Needs neither Qt nor Flask, and
does not need altium_monkey: the board is given as what altium_monkey makes of a file.

The board, seen from the top (mm). C3, R4, U2 and TP1 are on the bottom; MH1 and TP1
are not for the BOM.

    C1 C2 C10 J1 J2        row  parts          name
    C3                      1   C1 C2 C3 C10   100n
    R1 R2 R3 R4  U1  U2     2   D1 D2          LED green 0603 (their description)
    D1 D2      TP1   MH1    3   J1             (No Comment)
                            4   J2             (No Comment)
                            5   R1 R2 R4       10k
                            6   R3             1k
                            7   U1             MCU
                            8   U2             LDO

Two parts with one designator: write_board(folder, rename={"R2": "R1"}).
"""
from __future__ import annotations

import hashlib
import json
import struct
import sys
import threading
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from unittest import mock

import support  # noqa: F401  (first, see there)
from pcb_model import SVG_NS, PcbModel


def component(designator: str, *, layer: str = "TOP", footprint: str = "0603",
              description: str = "", uid: str | None = None, kind: int = 0,
              attrs: dict | None = None, **parameters: str) -> SimpleNamespace:
    """A component as altium_monkey has it. attrs: other attributes, such as library_ref."""
    return SimpleNamespace(
        designator=designator, layer=layer, footprint=footprint, description=description,
        source_unique_id=f"\\UID{designator}" if uid is None else uid, component_kind=kind,
        parameters={name.replace("_", " "): text for name, text in parameters.items()},
        **(attrs or {}))


class Part(NamedTuple):
    """A component and where it is: its centre and size (mm)."""
    comp: SimpleNamespace
    x: float
    y: float
    w: float = 4.0
    h: float = 2.0


_CAP = dict(Comment="100n", Value="100n", MPN="CAP-100N", description="Ceramic capacitor")
_RES = dict(attrs={"library_ref": "RES_0603"}, description="Resistor")

BOARD: tuple[Part, ...] = (
    Part(component("C10", **_CAP), 30, 10),  # not in natural order, as in a real file
    Part(component("C1", **_CAP), 10, 10),
    Part(component("C2", **_CAP), 20, 10),
    Part(component("C3", layer="BOTTOM", **_CAP), 10, 20),
    Part(component("R1", Comment="10k", Value="10k", **_RES), 10, 30),
    Part(component("R2", Comment="10k", Value="10k", **_RES), 20, 30),
    Part(component("R3", Comment="1k", Value="1k", **_RES), 30, 30),
    Part(component("R4", layer="BOTTOM", Comment="10k", Value="10k", **_RES), 40, 30),
    Part(component("D1", description="LED green 0603"), 10, 40),
    Part(component("D2", description="LED green 0603"), 20, 40),
    Part(component("J1", footprint="HDR"), 40, 10),
    Part(component("J2", footprint="HDR"), 50, 10),
    Part(component("U1", footprint="QFN32", Comment="MCU", MPN="MCU-32", Rating="85C",
                   description="Microcontroller"), 60, 30, 10, 10),
    Part(component("U2", layer="BOTTOM", footprint="SOT223", Comment="LDO", MPN="LDO-33",
                   description="Regulator"), 80, 30, 8, 8),
    Part(component("MH1", footprint="HOLE", kind=1), 90, 50),
    Part(component("TP1", layer="BOTTOM", footprint="TP", kind=5), 70, 50, 2, 2),
)
# (name, parts) of the BOM rows
ROWS = (("100n", ["C1", "C2", "C3", "C10"]), ("LED green 0603", ["D1", "D2"]),
        ("(No Comment)", ["J1"]), ("(No Comment)", ["J2"]), ("10k", ["R1", "R2", "R4"]),
        ("1k", ["R3"]), ("MCU", ["U1"]), ("LDO", ["U2"]))
BOM_PARTS = sum(len(parts) for _name, parts in ROWS)  # 14


# ------------------------------------------------------------------ the picture

def board_svg(parts: Sequence[Part]) -> str:
    """The board as altium_monkey draws it: a group per layer, and metadata on each shape."""
    ET.register_namespace("", SVG_NS)
    root = ET.Element(f"{{{SVG_NS}}}svg", width="100", height="60", viewBox="0 0 100 60")

    def add(parent: ET.Element, tag: str, **attrib: object) -> ET.Element:
        return ET.SubElement(parent, f"{{{SVG_NS}}}{tag}",
                             {name.replace("_", "-"): str(value) for name, value in attrib.items()})

    add(root, "metadata", id="pcb-enrichment")
    scene = add(root, "g", id="scene")
    add(add(scene, "g", id="board-outline"), "path", d="M 0 0 L 100 0 L 100 60 L 0 60 Z",
        fill="none", stroke="#C0A000", stroke_width="0.1", data_feature="board-outline")
    layers = {name: add(scene, "g", id=f"layer-{name}", data_layer_role=role)
              for name, role in (("TOP", "copper"), ("BOTTOM", "copper"), ("PASTE", "paste"),
                                 ("OVERLAY", "silkscreen"), ("MECHANICAL", "mechanical"))}
    top = layers["TOP"]
    add(top, "rect", x=0, y=0, width=100, height=60, fill="#FF0000", data_primitive="fill",
        data_layer_role="copper", data_net_index="1")  # a pour
    add(top, "line", x1=1, y1=1, x2=50, y2=1, stroke="#FF0000", stroke_width="0.2",
        data_primitive="track", data_layer_role="copper", data_net_index="1")
    add(top, "circle", cx=5, cy=5, r=0.3, fill="#FFFFFF", data_hole_owner="via")
    add(layers["OVERLAY"], "line", x1=2, y1=58, x2=20, y2=58, stroke="#FFFF00",
        stroke_width="0.2", data_primitive="track", data_layer_role="silkscreen")

    for i, (comp, x, y, w, h) in enumerate(parts):
        def owned(role: str) -> dict:
            return dict(data_component=comp.designator, data_component_uid=f"{i:08X}",
                        data_layer_role=role)

        copper = layers["BOTTOM" if "BOTTOM" in comp.layer else "TOP"]
        for pad, left in (("1", x - w / 2), ("2", x + w / 4)):
            for parent, role in ((copper, "copper"), (layers["PASTE"], "paste")):
                add(parent, "rect", x=left, y=y - h / 2, width=w / 4, height=h, fill="#FF0000",
                    data_primitive="pad", data_pad_designator=pad, data_net_index="2",
                    **owned(role))
        # Reaches beyond the part, as the outline on the silkscreen often does
        add(layers["OVERLAY"], "line", x1=x - w, y1=y - h, x2=x + w, y2=y - h, stroke="#FFFF00",
            stroke_width="0.2", data_primitive="track", **owned("silkscreen"))
        add(layers["MECHANICAL"], "rect", x=x - w, y=y - h, width=2 * w, height=2 * h,
            fill="none", stroke="#FF00FF", data_primitive="track", **owned("mechanical"))
    return ET.tostring(root, encoding="unicode")


# ------------------------------------------------------------------ the model

_render_lock = threading.Lock()


@contextmanager
def _fake_renderer() -> Iterator[None]:
    """Let PcbModel._render_base_svg run without altium_monkey, on what to_svg() returns."""
    with _render_lock, mock.patch("pcb_model._layers_to_render", return_value=None):
        real = sys.modules.get("altium_monkey")
        sys.modules["altium_monkey"] = SimpleNamespace(PcbSvgRenderOptions=lambda **options: options)
        try:
            yield
        finally:
            if real is None:
                del sys.modules["altium_monkey"]
            else:
                sys.modules["altium_monkey"] = real


def make_model(parts: Iterable[Part] = BOARD, path: Path | None = Path("board.PcbDoc"),
               svg: str | None = None) -> PcbModel:
    """A model of made-up parts. Everything but reading the file and drawing it is real."""
    parts = tuple(parts)
    model = PcbModel()
    model.filepath = path
    if path is not None and path.exists():
        model.file_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    drawing = board_svg(parts) if svg is None else svg
    model._pcbdoc = SimpleNamespace(components=[part.comp for part in parts],
                                    to_svg=lambda options=None: drawing)
    model._build_bom()
    with _fake_renderer():
        model._render_base_svg()
    return model


def make_bom(*components: SimpleNamespace) -> list:
    """The BOM of some components, without a picture."""
    model = PcbModel()
    model._pcbdoc = SimpleNamespace(components=components)
    model._build_bom()
    return model.bom


# ------------------------------------------------------------------ files

_MARK = b"MADE-UP BOARD "


def board_bytes(leave_out: Sequence[str] = (), rename: dict[str, str] | None = None,
                note: str = "") -> bytes:
    """A .PcbDoc for load_board: an OLE file as far as uploads.py looks into it, holding the
    changes to BOARD. note: anything, to get a file with other contents."""
    content = _MARK + json.dumps(
        {"leave_out": list(leave_out), "rename": rename or {}, "note": note}).encode() + b"\n"
    end, free, fat = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD
    sectors = -(-len(content) // 512)
    header = bytearray(512)
    header[:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    struct.pack_into("<H", header, 30, 9)  # sectors of 512 bytes
    struct.pack_into("<I", header, 68, end)
    struct.pack_into("<109I", header, 76, 0, *[free] * 108)  # the table is in sector 0
    chain = [fat, *range(2, sectors + 1), end]
    return bytes(header) + struct.pack("<128I", *chain, *[free] * (128 - len(chain))) \
        + content.ljust(sectors * 512, b"\0")


def write_board(folder: Path, name: str = "board", **changes) -> Path:
    path = folder / f"{name}.PcbDoc"
    path.write_bytes(board_bytes(**changes))
    return path


class BoardLoader:
    """Stands in for PcbModel.load, for files made by board_bytes."""

    def __init__(self) -> None:
        self.gate = threading.Event()  # clear it to hold up a load half-way
        self.gate.set()
        self.loaded: list[Path] = []

    def __call__(self, path: Path | str, *, progress=None) -> PcbModel:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"File not found: {path}")
        if path.suffix.lower() != ".pcbdoc":
            raise ValueError(f"Unsupported file type: {path.suffix!r}. Expected .PcbDoc")
        if progress:
            progress(50, "Half-way")
        if not self.gate.wait(20):
            raise RuntimeError("the test never let the load go on")
        _before, mark, content = path.read_bytes().partition(_MARK)
        if not mark:
            raise RuntimeError("not an Altium file")
        changes = json.loads(content.partition(b"\n")[0])
        parts = []
        for part in BOARD:
            if part.comp.designator not in changes["leave_out"]:
                comp = SimpleNamespace(**vars(part.comp))
                comp.designator = changes["rename"].get(comp.designator, comp.designator)
                parts.append(part._replace(comp=comp))
        model = make_model(parts, path)
        self.loaded.append(path)
        return model

    def patch(self) -> mock._patch:
        return mock.patch.object(PcbModel, "load", self)


# ------------------------------------------------------------------ project

LOW_COST = r"""
[ProjectVariant1]
UniqueID=11111111-2222-3333-4444-555555555555
Description=Low cost
AllowFabrication=0
Variation1=Designator=R3|UniqueId=\UIDR3|Kind=1|AlternatePart=
Variation2=Designator=C2|UniqueId=\UIDC2|Kind=1|AlternatePart=
Variation3=Designator=R1|UniqueId=\UIDR1|Kind=2|AlternatePart=RES_4K7|AltLibLink_DesignItemID=RES_4K7|AltLibLink_Footprint=0402|AltLibLink_IsSameFootprint=False
ParamVariation1=ParameterName=Comment|VariantValue=4k7
ParamDesignator1=R1
ParamVariation2=ParameterName=Value|VariantValue=4k7
ParamDesignator2=R1
ParamVariation3=ParameterName=MPN|VariantValue=RC-4K7
ParamDesignator3=R1
Variation4=Designator=U1|UniqueId=\UIDU1|Kind=0|AlternatePart=
ParamVariation4=ParameterName=Rating|VariantValue=125C
ParamDesignator4=U1
"""


def write_project(folder: Path, name: str = "project", current: str = "Low cost",
                  variants: str = LOW_COST, encoding: str = "utf-8") -> Path:
    """A project whose variant "Low cost" leaves out R3 and C2, fits another part for R1
    and changes a parameter of U1. "Full" changes nothing."""
    path = folder / f"{name}.PrjPcb"
    text = (f"[Design]\nVersion=1.0\nCurrentVariant={current}\n{variants}\n"
            "[ProjectVariant2]\nDescription=Full\n\n[Parameter1]\nName=Rev\nValue=A\n")
    path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
    return path
