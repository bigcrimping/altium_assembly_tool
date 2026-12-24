<p align="center">
  <img src="assets/icon.svg" width="96" height="96" alt="Altium Assembly Tool icon">
</p>

# Altium Assembly Tool

A 2D PCB assembly viewer for Altium `.PcbDoc` files built with PySide6 and Altium-monkey. Step through the BOM, track which components have been placed, see which are not to be fitted (DNP), and save progress between sessions.

- **Find parts**: select a BOM row, or search, and its parts light up on the board ([Step through the BOM](#3-step-through-the-bom)).
- **Track placement** part by part or a row at a time, with undo ([Mark components as placed](#4-mark-components-as-placed)), on one board or a batch ([Build several boards](#6-build-several-boards)).
- **Assembly variants** from the `.PrjPcb`: DNP and alternate parts ([Load a project file](#2-optional-load-a-project-file-for-assembly-variants)).
- **Notes and issue flags** on parts and BOM lines ([Note problems](#7-note-problems)).
- **Export** the BOM as CSV, a progress report, and assembly sheets to print ([Export](#9-export)).
- **Desktop app or browser**, also from a tablet ([Browser mode](#browser-mode)).

To install it, see [Installation](#installation). For reference: [controls and shortcuts](#controls-and-keyboard-shortcuts), [files](#files), [command line](#command-line), [limitations](#limitations).

## How to use 

### 1. Open a PCB file

Click **Open File** and select a `.PcbDoc` file (the dropdown arrow next to it lists recently opened boards), or drop the file anywhere on the window. A progress dialog tracks the load. Once done, the board renders in the top pane and the BOM table populates below.

If a single `.PrjPcb` sits in the same folder it is loaded automatically for its assembly variants (DNP and alternate parts), and a `<board>.popstate.json` next to the board restores your saved placement progress.

**Drag and drop** works for these files, one at a time or together:

| Dropped file | Same as |
|---|---|
| `.PcbDoc` | **Open File** |
| `.PrjPcb` | **Load .PrjPcb** (a board has to be open, or dropped with it) |
| `.popstate.json` or another `.json` | **Open State** (likewise) |

A hint over the board shows what will be opened. The board is loaded first, then the project, then the progress. Of several files of a kind the first one counts; the status bar names those that were ignored. Nothing can be dropped while a board is loading or a dialog is open.

To carry on where you left off, tick **Reopen Last Board on Startup** in the dropdown of **Open File**. It is off by default, and a board given on the command line takes precedence.

If some components are drawn off the board, see [Correcting displaced channels](#correcting-displaced-channels).


<p align="center">
  <img src="assets/overview.png" width="900" alt="Board loaded — overview with the BOM table populated below" />
</p>



<p align="center">
  <img src="assets/bom-selected.png" width="900" alt="A BOM row selected — its components highlighted with designator labels, others dimmed" />
</p>


### 2. (Optional) Load a project file for assembly variants

Click **Load .PrjPcb** and select the `.PrjPcb` file for the same project. This reads the project's assembly variants and applies the one last selected in Altium. Pick another in the **variant box** next to the button, or **[No Variations]** for the base design. A variant can leave parts out and swap parts.

Parts it leaves out (**Do Not Place**, DNP):

- DNP component refs appear **red** in the BOM table.
- DNP components show a **red X** overlay in the board view when their BOM row is selected. **Show DNP** highlights all of them at once.
- DNP parts count as already placed for the purpose of row completion — so a row with one real part and one DNP part turns green once the real part is double-clicked.
- Parts are matched by Altium's UniqueId, so a variant entry still finds its part after a re-annotation, or if it was written with a placeholder such as `C?`. The designator is used if the UniqueId is not on the board, or several parts share it. The status bar warns about an entry that matches no part.

<p align="center">
  <img src="assets/dnp.png" width="900" alt="DNP parts shown with X markers on the board and coloured refs in the BOM" />
</p>

Parts it swaps (an **alternate part**, or changed parameters such as another value):

- The BOM lists what is actually fitted: a swapped part leaves its base row and joins the row of parts identical to it, or gets a row of its own. Quantities, search, the details card and its distributor links all follow.
- Rows holding such parts have an **ALT** (alternate part) or **VAR** (changed parameters) badge and their name in italics. The tooltip says which parts are swapped and what they replace; the details card shows the base part next to the fitted one.
- An alternate with a different footprint is flagged there ("footprint differs in this variant: X → Y"). The board view still draws the footprint in the `.PcbDoc`.
- An alternate for which the project file gives no part number shows the alternate's library name instead, never the base part's number.
- If a swapped part is not in the BOM (the project and board files are out of step), the status bar warns that the change was not applied.

Switching variants keeps your placement progress, and the selected row if that part is still in the BOM. Variants of the same name are told apart by a suffix (`Name_1`), and one without a name is listed as `Variant N`.

### 3. Step through the BOM

Click any row in the BOM table to highlight that component group on the board (all other components dim).

Navigate with:
- **◄ Prev / Next ►** buttons in the toolbar
- **Up / Down arrow keys**
- **Clear Selection** to return to the full board view

Selected components show yellow **designator labels** on the board (toggle with the **Labels** button).

#### Search

Use the **filter box** above the BOM to search by designator, name, part number, or note. Several words must all match, in any order, and punctuation and case do not matter. Turn off **Include PN** to leave out part numbers, other part parameters, and notes, or **Include Refs** to leave out designators. **Hide Fitted** hides rows with nothing left to place.

While no row is selected, a search also highlights the matching parts on the board in **reddish purple** (a selected row is blue), so typing `100n` or `U1` shows where those parts are. It highlights exactly the rows left in the table, and the status bar counts them ("Search: 4 rows, 37 parts (21 on this side)"). Labels are left off when more than 150 matching parts are on the viewed side. Selecting a row, or **Show DNP**, takes over the board; **Clear Selection** brings the matches back.

To **find one part**, type its whole designator in the filter box and press **Enter** (`ic6` finds IC6). Only that part is highlighted, not the rest of its BOM row. The view switches to the side it is on (**Both Sides** stays as it is) and zooms to it, whether Auto Zoom is on or not. Its details card opens, its BOM row flashes, and the status bar says where it is ("IC6 — top side — LM358"). Unlike the filter, this also reaches parts that are not in the BOM, such as test points, though those cannot be marked as placed. If several parts share the designator, all of them are highlighted. The part stays highlighted until you edit the filter text, step to or select a row, or use **Clear Selection**, **Show DNP** or **Esc** (which closes the details card first); switching to another variant, unit or board ends it too. With any other text, Enter does nothing.

#### Order

The **Order** box sorts the BOM. The row numbers, the steps and the exports all follow it, and the selected row stays selected:

| Order | Rows |
|---|---|
| Designator | C1…, R1…, U1… (the default) |
| Assembly order | Lowest parts first, see below; then the largest quantity, then by designator |
| Quantity | Largest first |
| Name / value | Alphabetical |
| Part number | Alphabetical, rows without one last |
| Remaining | Most parts left to place on the viewed side first |

Clicking the header of the **#**, **QTY**, **To Place**, **Name** or **Part Number** column picks the matching order. The choice is remembered.

Under **Remaining**, rows do not move while you place parts, undo, or switch sides or units. They are sorted again when you pick the order, click **Re-sort** (or the **To Place** header), open a board, or switch variants.

**Assembly order** is a rule of thumb: Altium's BOM has no part heights, so it goes by the designator letters and some words in the footprint, description and name. It runs resistors, small capacitors, diodes / LEDs / ferrites, inductors, transistors, ICs, crystals, then tall parts (electrolytics, displays, modules, relays), switches, connectors and batteries, hardware, through-hole parts, and test points at the end. Check it against your own board. The rules are the `ASSEMBLY_RULES` table in `bom_order.py`, one line each, and the first that matches a part counts; when running from source, you can edit it to suit the way you work.

#### View helpers

- **Fit Selection** zooms to the selected row's components, or to the search matches; **Auto Zoom** does this automatically on every step and search.
- **Single-click** any component on the board to identify it — its designator, value, and description appear in the status bar, its BOM row flashes, and a **details card** opens in a corner of the board view. The card shows the name, part number, description, footprint, side, placed/DNP status and BOM row, with buttons to copy the designator and part number. Its **Digi-Key**, **Mouser**, **LCSC** and **Octopart** buttons search for the part number (or the name, if there is none) in your web browser; nothing is looked up until you click one. Close the card with **✕** or **Esc**.
- **Silkscreen** shows the silkscreen outlines and text on the board.
- The status bar's right side shows overall progress ("Fitted 135/456 (29.6%)").

### 4. Mark components as placed

With a BOM row selected, **double-click a component pad** in the board view to mark it as placed:


<p align="center">
  <img src="assets/placed.png" width="900" alt="Placed components with green border boxes and bold green refs in the BOM" />
</p>

- A **green border box** appears around the component. It is drawn while the component is highlighted (by its row, a search or **Show DNP**), not on the full board view.
- The ref turns **bold green** in the Top Refs or Bottom Refs column.
- When every ref on one side is placed, that side's cell turns green.
- When every ref in the row (both sides, excluding DNP parts) is placed, the **whole row turns green**.

> While a BOM row is selected, double-click only works for the refs in that row, on the currently viewed side. This prevents accidental mis-clicks on dense boards. With **Show DNP** on it only works for DNP parts, and with **no row selected** it works for **any** part on the viewed side.

Double-clicking a placed component toggles it back to unplaced. **Ctrl+Z / Ctrl+Y** undo and redo placement changes, up to 200 steps.

To work through the BOM faster:

- **Place Row & Next** (or **Space**) marks every remaining part of the selected row *on the side you are viewing* as placed, then moves to the next row that still has parts to place on that side. DNP parts are left alone. It is a single undo step: **Ctrl+Z** unmarks exactly those parts and returns to the row.
- **Next Unplaced** (or **N**; **Shift+N** for the previous one) jumps between rows that still have parts to place on the viewed side.

Both skip rows hidden by the filter box, Hide Fitted or Issues Only, and stop at the end of the list instead of wrapping around.

### 5. Switch board sides

Use **Top Side / Bottom Side** in the toolbar to flip the board and view the other side. The highlighted components and placement markers update automatically, and each side keeps its own zoom.

**Both Sides** shows the top and the bottom (seen from below) next to each other, so that all parts of a row are visible at once. Drag the divider to give one more room.

- Each pane shows the highlights, labels and markers of the parts on its side, and has its own zoom and pan. Clicking or double-clicking acts on the side of that pane, and the details card opens in it.
- The *viewed side* is then both: **Place Row & Next** places the parts of the row on both sides, **Next Unplaced** stops at rows with parts left on either, and the **Remaining** order counts all of them. To place one side at a time, view that side.
- **Fit View** (**Ctrl+0**), **Fit Selection** and **Auto Zoom** act on both panes. A pane without selected parts shows the whole board.

### 6. Build several boards

Each board of a batch is a **unit** with its own progress. The **unit box** in the toolbar shows the active unit and how far it is; everything you mark as placed goes to that unit.

- **New Unit** adds an empty one and switches to it. Give it a name or serial number, or keep the suggested "Unit 2".
- **◄ / ►** or the box switch units. The selected BOM row, filters and board side stay as they are, so you can fit the same row on one board after another.
- **Rename** and **Delete** act on the active unit. Names must be unique, and the last unit cannot be deleted.

With more than one unit, the progress display adds the whole batch: "Fitted 35/77 (45.5%) | Unit 2 of 5 — batch 37%". Switching units clears the undo history, so **Ctrl+Z** never changes another unit.

### 7. Note problems

What goes wrong during a build can be recorded with the progress: a **note** (up to 500 characters), an **issue flag**, or both.

- On a **part of one unit** ("R12 of this board is tombstoned"): click the part on the board, then **Note…** in its details card.
- On a **BOM line, for all units** ("use reel B"): right-click the row and pick **Add Line Note…**. In the browser, use the **Note…** button that a row shows under the mouse and while it is selected.

In the editor, **Enter** or **Ctrl+Enter** saves, **Shift+Enter** starts a new line and **Esc** cancels. **Clear** empties the note, and saving it empty removes it; until you save, **Esc** brings it back. Notes are not part of undo: **Ctrl+Z** only takes back placement.

| Marker | Flag |
|---|---|
| White circle, **i** | None, just a note |
| Black square, **S** | Substituted |
| Blue diamond, **?** | Missing / out of stock |
| Yellow triangle, **R** | Damaged / needs rework |
| Dark red octagon, **!** | Problem, do not ship |

- **On the board**, every part of the active unit with a note or flag has its marker at the top right corner, whatever row is selected. **Note Markers** hides them.
- **In the BOM**, a row shows the most serious marker of its line and its parts on this unit. The tooltip has the notes, and so does the details card.
- **Issues Only** shows just the rows with a note or flag. The filter box finds the text of notes and the names of flags too, unless **Include PN** is off.
- The unit box and the progress display count the unit's **issues**: its flagged parts. Notes without a flag do not count.

A line note belongs to the part type: part number, name, value and footprint. It stays with it when the BOM is sorted. If the active variant fits another part instead, the note is not shown, but it is kept and comes back with the part.

### 8. Save and reload progress

- **Save State** — writes the progress of all units to a `.json` file (defaults to `<board>.popstate.json` in the same folder as the `.PcbDoc`).
- **Open State** — reloads a previously saved session.
- **Auto Save** — when toggled on, progress is saved to `<board>.popstate.json` after every change (the setting is remembered between sessions).

If a change to any unit is unsaved, the app asks before closing or loading another file. Only switching between units does not count as a change.

The file also records which board and variant it is for (see [Progress file](#progress-file) for the format). When a board is opened, its progress file is checked against it, and an orange **banner** says if something is wrong:

- **The board file has changed** since the progress was saved: the progress is shown, and you choose **Use Anyway** (it becomes the progress of the file as it is now) or **Start Fresh** (nothing placed; the old file is kept as `<board>.popstate.bak.json`). Until you choose, you can carry on, and the question comes back the next time the board is opened. **Open State** asks before it loads progress saved for another board.
- **Placed parts, or parts with a note, that are no longer on the board** are listed. They stay in the file, but do not count.
- **The variant differs**: the variant the progress was saved for is selected if the project has it. Otherwise the banner says so and the project's own selection is shown. Changing the variant later updates the file.
- **The progress file cannot be read**: you start with nothing placed, and the unreadable file is kept as a backup when progress is next saved.

### 9. Export

The **Export** menu saves three files, all for the active variant and in the current BOM order:

- **BOM as CSV**: one line per row, with its top, bottom and DNP refs, the variant mark, the placed and to-place counts, the flag and note of the line, and the flags and notes of its parts on the active unit. It opens directly in Excel. A text that starts with `=`, `+`, `-`, `@`, a tab or a line break gets an apostrophe in front, so that no spreadsheet runs it as a formula.
- **Progress Report**: a single HTML page with the progress of every unit and the batch, the issues and notes of every unit and BOM line, the parts still to place on the active unit, and the DNP list. It always covers the whole BOM.
- **Assembly Sheets**: a page to print for each BOM row, with its refs as a checklist, its notes (a ref with one has the character of its marker, such as **[R]**) and a picture of the board with its parts highlighted. A row with parts on both sides gets a picture of each; the bottom is seen from below, as on the screen. The desktop app saves a PDF, for **A4** or **Letter** paper as set in the menu. The browser downloads an HTML page: open it and print it, choosing the paper there.

Two options in the menu apply to the CSV and the sheets. **Only Rows Shown in the Table** leaves out what the filter box, Hide Fitted and Issues Only hide, and **Leave Out Completed Rows** those with nothing left to place on either side. Rows keep the number they have in the table.

### 10. Remembered settings

The desktop app remembers between sessions:

- the window's size and position, whether it is maximized, the divider between board and BOM, and the BOM column widths if you changed them (they otherwise follow the width of the window). A window whose monitor is gone opens on one that is there;
- the toggles **Labels**, **Note Markers**, **Silkscreen**, **Auto Zoom**, **Hide Fitted**, **Issues Only**, **Include PN**, **Include Refs**, **Auto Save** and **Both Sides**;
- the BOM order and the paper size of the assembly sheets;
- the last 8 boards opened, and **Reopen Last Board on Startup**.

The selection, filter text, **Show DNP**, zoom, a single viewed side and the two row options of the **Export** menu are not remembered. **Reset Layout**, in the dropdown of **Open File**, brings back the default window size, divider and column widths.

---

## Controls and keyboard shortcuts

These are for the desktop app; the browser's differences are listed under [Browser mode](#differences-from-the-desktop-app).

| Action | Control |
|---|---|
| Open a board, project or progress file | Drop it on the window |
| Zoom | Scroll wheel (pinch on touch screens in browser mode) |
| Pan | Left-drag (one-finger drag on touch screens in browser mode) |
| Fit to window | **Fit View** button or **Ctrl+0** |
| Zoom to selected row or search matches | **Fit Selection** button (or **Auto Zoom** toggle) |
| Find one part on the board | Type its designator in the filter box and press **Enter** |
| Next / previous row | **Next ►** / **◄ Prev** buttons or **Down** / **Up** |
| Next / previous row with parts to place (viewed side) | **Next Unplaced** button or **N** / **Shift+N** |
| Identify a component and show its details | Single-click it |
| Close the details card, then leave a found part | **Esc** (or the card's **✕** button) |
| Mark placed / unplaced | Double-click it (double-tap on touch) |
| Mark the whole row placed (viewed side) and advance | **Place Row & Next** button or **Space** |
| Undo / redo a placement change | **Ctrl+Z** / **Ctrl+Y** or **Ctrl+Shift+Z** |
| Edit the note on a part | **Note…** in its details card |
| Edit the note on a BOM line, or copy its refs | Right-click the row |
| Order the BOM by a column | Click the header of #, QTY, To Place, Name or Part Number |
| Resize a BOM column | Drag its header border, or double-click it to auto-fit |

**Space**, **N**, **Ctrl+Z / Ctrl+Y** and **Ctrl+0** work wherever the focus is, except that the first three act on the text while you are typing in the filter box or a note. Because Space is taken, use **Enter** to press a button reached with Tab.

---

## BOM table reference

| Column | Description |
|---|---|
| # | Row number in the current order |
| QTY | Total designators in the group |
| Placed | How many are placed or DNP |
| To Place | Remaining to physically place |
| Name | Component comment or value (else its part number or description), with an **ALT** / **VAR** badge and note marker if it has one |
| Part Number | Manufacturer / supplier part number (MPN, SKU) from the component's parameters, blank if there is none |
| Top Refs | Designators on the top side |
| Bottom Refs | Designators on the bottom side |

- A row holds the parts with the same part number, name, value and footprint. A part with no comment, value or part number goes by its description instead; one without that either is listed as **(No Comment)**, in a row of its own.
- Parts of an Altium type that is not for the BOM (Mechanical, Graphical, and those marked "No BOM") have no row.
- Hovering the Name or Part Number shows the component's description, variant changes and notes.

---

## Toolbar reference

| Section | Controls |
|---|---|
| *(file)* | Open File (dropdown: recent files, Reopen Last Board on Startup, Reset Layout), Load .PrjPcb, variant box, filename |
| **Unit** | ◄, unit box, ►, New Unit, Rename, Delete |
| **Steps** | ◄ Prev, Next ►, Place Row & Next, Next Unplaced, step counter |
| **View** | Fit View, Fit Selection, Auto Zoom, Labels, Note Markers, Silkscreen, Clear Selection, Show DNP |
| **Config** | Save State, Open State, Auto Save, Export |
| **Board Side** | Top Side, Bottom Side, Both Sides |

The BOM panel header has the **Hide Fitted** and **Issues Only** toggles, the **Order** box with **Re-sort**, and the **filter box** with its **Include PN** and **Include Refs** toggles.

---

## Visual reference

| Indicator | Meaning |
|---|---|
| Blue component | Part of the selected BOM row |
| Reddish purple component | Matches the filter box (no row selected), or was found with **Enter** in it |
| Green border box on highlighted component | Manually marked as placed |
| Red X on highlighted component | DNP / No Fit (from .PrjPcb) |
| Yellow designator label | Component of the selected BOM row, or a search match (Labels toggle) |
| Marker with **i**, **S**, **?**, **R** or **!** on a component or in the BOM | It has a note or issue flag (see [Note problems](#7-note-problems)) |
| Bold green ref in BOM | That designator is placed |
| Red ref in BOM | That designator is DNP |
| Orange **ALT** / **VAR** badge in BOM | The active variant fits an alternate part / changes parameters in this row |
| Green cell in BOM | All refs on that side are done |
| Green row in BOM | All refs (both sides) are done |
| Row flashing amber in BOM | It holds the component just clicked on the board |
| Orange/white striped pad | Pin 1 marker |

---

## Files

`<board>` is the name of the `.PcbDoc` without its extension. The Altium files are only read, never changed.

| File | Use |
|---|---|
| `<board>.PcbDoc` | The board |
| `*.PrjPcb` | Assembly variants. Loaded automatically if it is the only one in the folder of the board |
| `<board>.popstate.json` | Progress. Loaded automatically from the folder of the board; written by **Save State** and **Auto Save** |
| `<board>.popstate.bak.json` | Backup of a progress file that was unreadable or replaced by **Start Fresh** (then `.bak2.json`, …) |
| `<board>.anchors.json` | Optional position corrections, see below. Loaded automatically from the folder of the board |
| `<board>_BOM.csv`, `<board>_progress.html`, `<board>_assembly.pdf` | Suggested names of the exports. An active variant is added: `<board>_Low cost_BOM.csv`. The sheets of the browser UI are an `.html` |

Boards uploaded in the browser are kept in a folder of their own, see [Loading a file](#loading-a-file).

The [remembered settings](#10-remembered-settings) are not in a file: on Windows they are in the registry, under `HKEY_CURRENT_USER\Software\altium_assembly_tool`.

### Progress file

```json
{
  "version": 2,
  "board": {"file": "main.PcbDoc", "sha256": "1f45e5b1…"},
  "variant": "Low cost",
  "active_unit": "92527bdf",
  "units": [
    {"id": "07903f10", "label": "Unit 1", "created": "2026-01-30T09:12:44Z",
     "updated": "2026-01-30T11:40:02Z", "placed": ["C1", "C2", "R1"]},
    {"id": "92527bdf", "label": "SN 0002", "created": "2026-01-31T08:05:10Z",
     "updated": "2026-01-31T08:31:57Z", "placed": ["C1"],
     "parts": {
       "R12": {"flag": "rework", "note": "tombstoned",
               "created": "2026-01-31T08:20:11Z", "updated": "2026-01-31T08:20:11Z"}
     }}
  ],
  "line_notes": [
    {"key": ["pn", "RC0402FR-0710KL", "10k", "10k", "R_0402"], "flag": null, "note": "use reel B",
     "created": "2026-01-31T08:06:30Z", "updated": "2026-01-31T08:06:30Z"}
  ]
}
```

`sha256` is the checksum of the board file. `parts` holds the notes on the parts of a unit and `line_notes` those on BOM lines; both are left out if there are none. A `flag` is `substituted`, `missing`, `rework`, `problem` or `null`. The `key` is what the BOM groups parts by.

Unknown keys are kept when the file is saved. Files of earlier versions (`{"placed": [...]}`) open as a single unit and are converted the next time they are saved.

### Correcting displaced channels

Some components can be drawn off the board when a multi-channel design's room definitions have been deleted. To correct this, add a `<board>.anchors.json` giving the right position of one component from each displaced channel, in mm from the board origin:

```json
{"U2": [13.329, 94.066]}
```

All components of that channel that lie outside the board outline are shifted by the same amount. A file with a mistake in it is ignored, and the status bar says so.

---

## Command line

```
python main.py [file] [--browser [options]]
```

| Argument | Use |
|---|---|
| `file` | `.PcbDoc` to open on launch |
| `--browser` | Start the browser UI instead of the desktop app. Its options `--port`, `--host`, `--token` and `--boards-dir` are described under [Starting the browser UI](#starting-the-browser-ui) |
| `--help` | List all options |

---

## Limitations

- The assembly order is a heuristic: Altium's BOM has no part heights (see [Order](#order)).
- Alternate parts have only been tested with made-up variants, not with a real project that uses them. Check the first such build against Altium's own BOM.
- The board view always draws the footprints in the `.PcbDoc`, also for an alternate part with another footprint.
- The desktop app does not notice if another program changes the progress file of the open board. The last one to save wins, so do not open the same board in two programs, such as two desktop windows, or one and the browser UI.

---

## Browser mode

The tool includes a browser-based UI as an alternative to the desktop window. It runs a local Flask web server and opens your default browser automatically — useful when you want to avoid the PySide6 dependency, or to work on a tablet at the bench. By default the server only listens on `127.0.0.1`, so the interface is reachable from the same machine only; see [Using it from a tablet or phone](#using-it-from-a-tablet-or-phone).

<p align="center">
  <img src="assets/browser.png" width="900" alt="Browser-mode UI running in a web browser" />
</p>


### Starting the browser UI

```
python main.py --browser
```

Or to load a PCB file immediately on launch:

```
python main.py --browser "C:\path\to\board.PcbDoc"
```

The server URL is printed to the terminal and the browser opens automatically:

```
Serving at http://127.0.0.1:4321  (Ctrl-C to quit)
```

These options only have an effect together with `--browser`:

| Option | Default | Use |
|---|---|---|
| `--port PORT` | `4321` | Port the server listens on |
| `--host HOST` | `127.0.0.1` | Address it listens on. `0.0.0.0` lets other devices on the network in, with an access token (see [Using it from a tablet or phone](#using-it-from-a-tablet-or-phone)) |
| `--token TOKEN` | random, if other devices are let in | Access token to use, at least 16 letters, digits, `-` or `_` |
| `--boards-dir DIR` | none | Folder of boards to list in the load dialog. Repeat it for more folders |

The browser UI does not need PySide6. To install without it, delete the `PySide6` line from `requirements.txt` before [Step 4](#step-4--install-dependencies).

### Loading a file

Click **Open PCB** in the toolbar at any time to open or switch boards; the dialog also appears by itself while no board is open. There are three ways:

- **Upload**: **Choose Files…**, or drop the files anywhere on the page. Give it a `.PcbDoc`, and with it, if you like, its `.PrjPcb` (for the assembly variants) and a `.popstate.json` to carry on from. A board dropped on the page is opened at once.
- **Boards on the server**: a list of the boards in the `--boards-dir` folders and in the folder of the board given on the command line. It goes four levels of subfolders deep, leaves out Altium's `History` folders, and stops at 200 boards. Click one to open it.
- **Path**: type the full path of the board, and optionally of its `.PrjPcb`, on the computer that runs the tool. Not available when an access token is in use.

A board from the list, by its path or on the command line gets the `.PrjPcb` in its folder, if there is just one (as in the desktop app). An uploaded board only has a project that was uploaded. The last 8 boards opened in this browser are listed under **Recent**.

**Uploaded boards** are copied to the computer that runs the tool, at most 256 MB at a time (16 MB each for the project and the progress file), into `%LOCALAPPDATA%\AltiumAssemblyTool\uploads` (Windows), `~/Library/Application Support/AltiumAssemblyTool/uploads` (macOS) or `~/.local/share/AltiumAssemblyTool/uploads` (Linux). Set the environment variable `ALTIUM_ASSEMBLY_UPLOADS` to use another folder.

- Their progress is saved there, by the contents of the board: uploading the same file again, under any name, carries on where you left off. A project uploaded before is used again too, unless you send another. A board that was changed in Altium is a new board; send its old progress file with it to keep the progress.
- If you send a progress file and there is progress already, yours is used and the other is kept next to it as `.popstate.bak.json`.
- The 10 uploaded boards opened last are kept. Older ones are removed with their project, but **never their progress**: upload the board again to get back to it.
- **Export ▸ Progress File** downloads the [progress file](#progress-file) of the open board, uploaded or not. Upload it with the board on another computer, or open it in the desktop app with **Open State**.

### Using it from a tablet or phone

Run the tool on the computer that has the files, listening on the network:

```
python main.py --browser --host 0.0.0.0 --boards-dir "C:\boards"
```

It prints a link for each address of the computer. Open one on the other device:

```
Serving at http://127.0.0.1:4321/?token=…  (Ctrl-C to quit)
On other devices on the network, open:
  http://192.168.1.20:4321/?token=…
```

`--host` can also be the address of a single network interface. Windows may ask whether to let Python through the firewall. If the address of the computer changes, start the tool again.

**Security.** Only do this on a network you trust:

- **Whoever has the link can see and control the session.** The access token in it is random and new at every start, and every device needs it, also the computer itself. After the first visit it is kept in a cookie, and disappears from the address bar. Without it the server answers nothing but "Access denied". If you get that page after following a link in a web mail or chat page, press **continue**.
- **The connection is not encrypted** (plain HTTP). Someone who can listen in on the network can read the token. Don't forward the port to the internet; use a VPN to work from elsewhere.
- `--token` sets a token of your own, so that the link stays the same. Other users of the computer may see it in the list of running programs. It also switches these rules on without `--host`.
- **The packaged `.exe` has no console** to print the links in. Use `--token` there and put the link together yourself: `http://<address of the computer>:4321/?token=<token>`.
- Clients can only open boards they upload and those in the `--boards-dir` folders and the folder of the board on the command line, including their subfolders. Any other path is refused, also by way of `..` or a link. The names and paths of the listed boards are shown to clients.
- The server only answers to the addresses and the name of the computer, and refuses requests from other web pages. This also holds without `--host`.
- The server is the one built into Flask, made for development. It does for a few devices on a workshop network, not for public use.

### Several windows and devices

Up to 16 windows or devices can use the tool at a time, and see each other's changes at once. The toolbar shows how many are connected. A browser only keeps up to six connections to a server, so don't open more than five windows in the same one.

| Shared by all | Separate in each window |
|---|---|
| The open board and the variant | The unit it is on |
| The units, and what is placed on them | Viewed side, zoom, selected row, details card |
| Notes and issue flags | Filters, BOM order and view toggles |

- **Each window is on its own unit**, so that two people can each build a board, and nobody's next part ends up on another board because someone else switched. The progress of all units is kept up to date in the unit box. A new window, and the desktop app, starts on the unit that was used last.
- **Opening another board**, or picking another variant, does so for everyone. Before another board is opened, you are asked if others are connected.
- **The same part at the same time**: the last change counts, and all windows show it.
- **Undo** only takes back what was done in this window. Parts that someone else changed in the meantime are left as they are.
- **The same note at the same time**: you are told if someone else saves the note you are editing. Saving yours does not go through the first time; save again to replace theirs.
- **If the connection is lost**, an orange bar says so and nothing can be changed. The window connects again by itself and catches up, keeping your place. If the tool was started again with a new token, open the new link first.

### Differences from the desktop app

| Feature | Desktop | Browser |
|---|---|---|
| File picker | Native OS dialog + recent-files dropdown, or drag and drop | Upload (or drag and drop), list of boards on the server, or full file path (recent ones listed in the dialog) |
| Variant data (DNP, alternate parts) | **Load .PrjPcb** button, or auto-loaded from the board's folder | Uploaded or entered along with the board, or auto-loaded from the board's folder (not for uploads) |
| Save / load state | **Save State** / **Open State** buttons, optional **Auto Save** | Auto-saved on every change to `<board>.popstate.json` in the same folder, or with the uploaded board, and the toolbar says so if that fails; **Export ▸ Progress File** to download, upload with the board to load |
| Several windows on the same progress | — | Kept in step (see [Several windows and devices](#several-windows-and-devices)) |
| Note on a BOM line | Right-click the row | **Note…** button in the row |
| Copy the refs of a row, resize BOM columns | Right-click the row, drag the header border | — |
| Assembly sheets | PDF, A4 or Letter | HTML page to print from the browser |
| Keyboard shortcuts | ↑ / ↓, **Space**, **N / Shift+N**, **Ctrl+0** fits the view, **Ctrl+Z / Ctrl+Y** (or **Ctrl+Shift+Z**), **Esc** | The same (**Cmd** for **Ctrl** on a Mac), but ← → step through the BOM too, and **0** fits the view |
| Distributor links in the details card | Open in the default web browser | Open in a new tab |
| **Both Sides** view | Yes | One side at a time |
| Settings remembered between sessions | Window layout, toggles, BOM order, recent boards and more (see [Remembered settings](#10-remembered-settings)) | BOM order and recent boards, in each browser |
| Touch screens | — | One-finger pan, pinch zoom, tap to identify and show details, double-tap to mark placed |

The rest works as described for the desktop app: units, the checks of the progress file, search, ordering, notes and issue flags, the CSV and report exports, highlighting, labels, the details card, zooming, marking parts as placed, DNP, and switching sides.

---

## Requirements

- **Python 3.12** (`altium-monkey` does not install on any other version)
- **Git** (required to install `altium-monkey` from GitHub)

---

## Installation

### Step 1 — Check your Python version

Open a terminal (PowerShell or Command Prompt) and run:

```
python --version
```

You need **3.12.x**. If you see a different version, install Python 3.12 from [python.org](https://www.python.org/downloads/) and come back.

---

### Step 2 — Create a virtual environment

Try these commands in order until one works:

```
py -3.12 -m venv .venv
```

If that gives an error, try:

```
python3.12 -m venv .venv
```

If that also fails, and `python --version` already shows 3.12, just use:

```
python -m venv .venv
```

You should see a `.venv` folder appear in the project directory.

---

### Step 3 — Activate the virtual environment

**Windows (PowerShell):**
```powershell
.\.venv\Scripts\Activate.ps1
```

**Windows (Command Prompt):**
```
.venv\Scripts\activate.bat
```

Your prompt will change to show `(.venv)` when the environment is active.

> **PowerShell execution policy error?** Run this once, then try again:
> ```powershell
> Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
> ```

---

### Step 4 — Install dependencies

```
pip install -r requirements.txt
```

This installs PySide6, Flask (for browser mode) and `altium-monkey` (fetched directly from GitHub).

> **Git must be on your PATH for this to work.** Here's how to check and fix it:
>
> **Check:** Open a new terminal and run:
> ```
> git --version
> ```
> If you see something like `git version 2.x.x` you're good. If you get *"command not found"* or *"is not recognized"*, Git is either not installed or not on your PATH.
>
> **Fix — not installed:** Download and install Git from [git-scm.com](https://git-scm.com/downloads). During installation, leave the default option **"Git from the command line and also from 3rd-party software"** selected — this adds Git to your PATH automatically.
>
> **Fix — installed but not on PATH:** Open **Start → search "Environment Variables" → Edit the system environment variables → Environment Variables**. Under *System variables*, find `Path`, click Edit, and check whether a Git entry (e.g. `C:\Program Files\Git\cmd`) is listed. If not, click New and add that path (adjust to wherever Git is installed on your machine). Click OK on all dialogs, then **open a new terminal** (the old one won't pick up the change) and run `git --version` again to confirm.

---

### Step 5 — Run the app

```
python main.py
```

You should see the Altium Assembly Tool window open.

---

## Subsequent runs

You only need to activate the virtual environment, then run:

```
.\.venv\Scripts\Activate.ps1
python main.py
```

Or pass a `.PcbDoc` file directly to open it on launch:

```
python main.py "C:\path\to\your\board.PcbDoc"
```

---

## Running the tests

From the repository folder, with the virtual environment active:

```
python -m unittest discover -s tests -v
```

This needs nothing beyond `requirements.txt` and takes less than a minute. The tests use made-up boards, and keep their files and settings in a temporary folder: they do not touch your settings, uploads or boards, and open no window. Parts that lack something are skipped, with the reason shown:

- **Desktop app** — needs PySide6.
- **Browser UI** — the server needs Flask. The page itself is tested in a headless Chrome or Edge if one is installed; set `AAT_CHROME` to the path of another one, or to `none` to leave these tests out.
- **Real boards** — left out unless `AAT_TEST_BOARDS` names a `.PcbDoc` file or a folder of them, which are then loaded (and only read). This can take a while.

---

## Building Portable Executable (.exe)

To build a standalone portable Windows folder (no Python required on target PCs):

1. Install the build dependencies (this also installs the runtime ones):
   ```powershell
   pip install -r requirements-build.txt
   ```

2. Run the spec build:
   ```powershell
   pyinstaller altium_assembly_tool.spec --noconfirm
   ```

The standalone folder will be generated in `dist/AltiumAssemblyTool/`. Copy this folder to a flash drive or distribute it to end users.

> **Note on `hooks/`** — the build needs `hooks/hook-altium_monkey.py`. `altium_monkey`
> imports part of its public surface dynamically (`importlib.import_module` over a dict of
> module names), which PyInstaller's static analysis cannot see, so without that hook the
> bundle is missing modules and the packaged app fails to open any `.PcbDoc` with
> `No module named 'altium_monkey.…'`. The spec picks the hook up automatically via
> `hookspath=['hooks']` — just don't delete the directory.

### Verifying a build

The failure above only appears when a board is actually loaded, so a build that launches
fine can still be broken. Check the packaged app against a real `.PcbDoc` before shipping:

```powershell
dist\AltiumAssemblyTool\AltiumAssemblyTool.exe "C:\path\to\board.PcbDoc"
```

The board should render and the BOM should populate. Testing on a machine with no Python
and no `altium_monkey` installed is the only way to catch bundling gaps, since a dev
machine can satisfy imports from its own site-packages.
