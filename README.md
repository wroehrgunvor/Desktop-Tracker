# HELM — Hub for Logistics, Execution, and Movements

HELM is the fuel oil desk's operations tracker. It replaces the `Fuel Oil Schedule` spreadsheet: one schedule of
movements with the tank balances beside it, the deal legs and documents behind each row, and flags for what still
needs doing.

It runs entirely on your PC. The database stays on local disk, backups and documents go to OneDrive, and a second
operator can work in it from their own PC.

- [Using HELM](#using-helm)
- [How it works](#how-it-works)
- [Maintenance](#maintenance)

---

## Using HELM

### Starting and stopping

| To | Do this |
|---|---|
| Start | Click the **HELM** shortcut (Desktop, Start menu, or pinned to the taskbar), or run `run_tracker.bat`. |
| Stop | Close the window. A backup is written on the way out. |
| Stop while sharing is on | **Settings → Quit HELM**. Closing the window alone leaves HELM running so the other PC stays connected. |
| Pick up a new version | Quit as above, then start it again. Changes to the screens show on a refresh; changes to the rules or the database need the restart. |

The first run of `run_tracker.bat` creates `.venv` and installs the packages. If the project folder moves, run
`.venv\Scripts\python.exe make_shortcut.py` to remake the shortcuts.

### The four views

| View | Key | What it is for |
|---|---|---|
| **Operations Board** | `1` | The schedule: one row per movement, grouped by day, with a column per tank and the closing balance of each day. |
| **Tank Projection** | `2` | Daily balance of every tank against safe fill and minimum circulation, and the month-end gauges. Click a tank for its detail view: volume, specs from its certificates, and every movement through it. |
| **Term Deals & Open Docs** | `3` | Term contracts and their liftings, paperwork still to chase, and documents not yet linked to a movement. |
| **COAs** | `4` | Drop each certificate of analysis here. Shows every tank's latest specs and how recent they are. |

### Editing the schedule

It works like the spreadsheet: click a cell and type. There is no Save button.

- **Enter** saves and moves down, **Tab** saves and moves across, **Esc** cancels, **Ctrl Z** undoes your last change.
- **+ New Movement**, **+ Add row** on a day, or **N** adds a row.
- In a tank column type the barrels: `+` into the tank, `−` out of it (`-45k` works). A new volume is planned
  (yellow); press **A** or **Ctrl Enter** to make it the actual (green).
- The **›** at the start of a row opens the movement panel: deal legs, laycan, notes, tank allocation, checklist and
  documents.

| Key | In the schedule |
|---|---|
| `↑ ↓ ← →` | Move the cell cursor |
| `Enter` | Edit the cell; again to save and move down |
| `Tab` | Save and move across |
| `Alt Enter` | New line inside Movement |
| `Delete` | Empty the cell |
| `A` | Tank cell: planned ↔ actual |
| `Ctrl Enter` | Tank cell: save as actual |
| `Ctrl Z` | Undo |

| Key | When no cell is selected |
|---|---|
| `N` | New row |
| `/` | Search (searches every date) |
| `T` | Jump to today |
| `A` | Show only movements that need action |
| `?` | Help |
| `Ctrl S` | Back up to OneDrive now |

### Movements, deal legs and tanks

A **movement** is one row: a vessel, barge, rail delivery, tank transfer or bookout on a date. It gets a code such as
`FO-2611-027`.

- **Deal legs** are the buys and sells the movement fulfils (or an internal leg for a transfer). Each shows on its own
  line in the Deal cell. Buys are listed above sells; drag a leg up or down, on the board or by its grip in the panel,
  to set your own order.
- **Tank legs** are the barrels into (+) or out of (−) each tank. Each holds a planned volume and, once gauged, an
  actual. Balances use the actual where there is one, otherwise the planned.
- A movement with both a buy and a sell does not need a tank: the product goes straight through.

**Quantities**

| Unit | Means | Default barrels |
|---|---|---|
| `BBL` | Barrels | 1 |
| `KB` | Thousand barrels | 1,000 |
| `MT` | Metric tons | 6.35 bbl/mt for HSFO, 6.65 for everything else |
| `CARS` | Rail cars | 550 per car |

So 7,000 MT of LSFO counts as 46,550 bbl. The figure is saved on each deal leg and can be overridden there.

### Stages

| Stage | Reached when |
|---|---|
| **New Deal** | Deal legs logged, quantities entered |
| **Confirmed** | Tank assigned (BOSTCO only, and not needed with a buy and a sell) |
| **Nominated** | Transport named, inspector appointed, T4 # assigned (BOSTCO) |
| **In Progress** | Shore actuals entered on every tank leg |
| **Actualized** | Linkage confirmed and the inspector's final report on file |

You set the stage yourself. When a row has everything the next stage needs, HELM offers the step. The panel shows
exactly what is still missing.

### Colours and flags

- **Yellow** — planned volume, or still to fill in (TBN, T4 #, linkage). **Green** — actual recorded.
- **Orange** — LSFO. **Blue** — HSFO.
- **Red** — over gross safe fill. **Amber** — under minimum circulation.
- Type, location, incoterm and inspector colours follow the Excel schedule; see **Colour key** above the grid.

| Flag | Shows when |
|---|---|
| Tank limit | A tank on the movement closes that day over gross safe fill or under minimum circulation |
| `≠ 6,550` (Not balanced) | What comes in (bought, or out of a tank) and what goes out (sold, or into a tank) are more than 5% apart. The number is the barrels in between; hover for both sides. |
| No tank | A BOSTCO movement at New Deal or Confirmed has no tank leg and does not have both a buy and a sell |
| To do | A past movement is missing its linkage, an actual volume, or the final inspection report |

The **Attention** bar above the grid counts each flag; click one to show only those rows.

### Emails and PDFs

Save the email from Outlook (drag it to the desktop) or take the PDF itself, then drop it on the board or use
**Read email / PDF…**. HELM shows what it read and what it would change. Nothing changes until you confirm.

| Document | What it offers |
|---|---|
| Deal recap | A pre-filled New Deal movement, or the differences from the one already scheduled |
| T4 nomination | The T4 #, tank legs and inspector, and the move to Nominated |
| Inspector update / final report | Moving the movement to the day the transfer finished |
| Final report PDF (NMK, AmSpec, Camin) | The gauged barrels for each tank as the actuals, and the move to In Progress |

A scanned PDF has no text and cannot be read. Every file is also filed against its movement, so it can be opened from
the panel later.

### COAs

Drop a certificate on the **COAs** tab. The tank, sample date and specs are read for you to check. Each tank then
shows its latest specs, how many days ago it was sampled, and whether product has gone into the tank since.

### Settings

- **Paths and timing** — where the database and the cloud folder are, how long after an edit the backup runs, how
  many days of backups to keep, and the date from which open paperwork is tracked.
- **Tanks** — grade, safe fill, minimum circulation and rates of each tank.
- **Lists** — add your own locations, inspection companies, movement types, grades, incoterms and document types.
  They appear in the drop-downs straight away, in slate grey. One you added can be removed while nothing uses it.
  Stages, buy/sell/internal and units are fixed.
- **Share with another PC** — see below.
- **Restore** — bring back a cloud backup. The current database is copied to `Backups\PreRestore` first.
- **Quit HELM** — stops HELM while sharing is on.

A new movement type behaves like a vessel or barge (needs a transport name and a final report). A new location needs
no T4 # or tank; those rules belong to BOSTCO. A new grade counts as low sulphur.

### Two operators

**Settings → Share with another PC** lets a second operator open HELM in a browser on their own PC, at the address
shown there, with their name and a passcode.

- Their changes appear within a few seconds and the row flashes blue. An open movement shows who changed it last.
- If you both change the same field, the second save shows both values and asks which to keep.
- The database stays on the first PC, which must be on, awake and on the company network or VPN.
- Settings, Lists and Restore stay on the PC that holds the database.

### Backups and the Excel snapshot

- A copy of the database goes to OneDrive about a minute after your last edit, and when HELM stops. The status in the
  top bar shows the last backup; click it (or **Ctrl S**) to back up now.
- One copy per day is kept for 30 days.
- After each backup, and on **Export .xlsx**, HELM writes `Fuel Oil Schedule - Latest.xlsx` for the team. It is
  read-only: changes made in that file are not imported back.

---

## How it works

### Shape

```text
HELM shortcut ─► run_tracker.pyw ─► local web server (FastAPI) ─► SQLite database on local disk
                        │                    ▲
                        └─► Edge app window ─┘        backups, documents, Excel snapshot ─► OneDrive
```

- **No installer and no build step.** Python 3.14 in `.venv`, a plain HTML/CSS/JavaScript front end served as files,
  and Microsoft Edge opened as a window without browser controls.
- **Local first.** The server listens only on this PC (`127.0.0.1`, a free port chosen at start). With sharing on it
  listens on the company network on a fixed port (8765 by default) and other PCs must sign in.
- **One copy running.** Starting HELM again while it is running just opens another window onto it.

### Where things live

| What | Where |
|---|---|
| Live database | `%LOCALAPPDATA%\FuelOilOpsTracker\tracker.db` |
| Settings, logs, Edge profile | `%LOCALAPPDATA%\FuelOilOpsTracker\` (`settings.json`, `logs\tracker.log`, `EdgeProfile\`) |
| Copies taken before a database upgrade | `%LOCALAPPDATA%\FuelOilOpsTracker\PreUpgrade\` |
| Backups | `<OneDrive>\FuelOilOpsTracker\Backups\` (`tracker_latest.db`, `tracker_YYYY-MM-DD.db`, `PreRestore\`) |
| Documents | `<OneDrive>\FuelOilOpsTracker\Documents\<YYYY-MM>\<linkage or move code>\` |
| Excel snapshot | `<OneDrive>\FuelOilOpsTracker\Fuel Oil Schedule - Latest.xlsx` |

The folder is still called `FuelOilOpsTracker`, the program's earlier name, so that nothing had to move.

### Rules the design holds to

- **The live database never sits in OneDrive.** Syncing an open database corrupts it; Settings refuses such a path.
- **A database is never copied as a file while open.** Every backup, restore and pre-upgrade copy uses SQLite's
  backup API into a temporary file, checks it, then swaps it into place, so OneDrive only ever sees complete files.
- **Documents are stored by path relative to the cloud folder**, so they still open if OneDrive is at a different
  place on another PC. The same file dropped twice is recognised and kept once.
- **Nothing read from an email or PDF is applied without confirmation.**

### Data

| Table | Holds |
|---|---|
| `tanks` | Each tank's grade, gross and net safe fill, minimum circulation, rates |
| `movements` | One row of the schedule: date, type, location, stage, transport, T4 #, linkage, inspector, laycan, notes |
| `deal_legs` | Buys, sells and internal legs of a movement: counterparty, trade #, grade, incoterm, quantity, unit, bbl per unit, order |
| `tank_legs` | Barrels into or out of a tank on a movement: planned, BOL, actual |
| `gauges` | Month-end gauge readings and their gain or loss against book |
| `documents` | Filed emails and PDFs, their type, and the movement they belong to |
| `coas` | Specs read from a certificate, for a tank and sample date |
| `list_entries` | Entries added to the drop-down lists in Settings |

Balances, flags, checklists and reminders are not stored. They are worked out from these tables each time a view
loads, which is fast because the data is small.

### Upgrades

The database carries a schema number (currently 7). At start, and after a restore, HELM compares the database with
what the code expects, takes a copy into `PreUpgrade`, and applies the missing steps in one transaction: all of them
or none.

### Code map

| Path | What it does |
|---|---|
| `run_tracker.bat`, `run_tracker.pyw` | Launcher: starts the server, opens the window, stops on close |
| `make_shortcut.py` | Makes the HELM shortcuts with the icon and taskbar identity |
| `importer.py` | One-time import of the Terminal sheet of the old workbook (opened read-only) |
| `app/api.py` | Every request the screens make |
| `app/domain.py` | Tank projection, flags, stage checklist, balance check |
| `app/db.py` | Schema and upgrades |
| `app/constants.py` | Built-in lists, default conversions, identifier patterns |
| `app/lists.py` | The lists that can be added to in Settings |
| `app/mailread.py`, `app/intake.py` | Reading emails and PDFs, and working out what they would change |
| `app/coa.py` | Reading certificates of analysis |
| `app/vault.py` | Filing documents under the cloud folder |
| `app/backup.py`, `app/export_xlsx.py` | Backups, restore, and the Excel snapshot |
| `app/sharing.py` | Sign-in for the second PC, and the feed of recent changes |
| `app/config.py` | Paths and settings |
| `static/` | The screens: `index.html`, `css/`, `js/` (one module per view or concern), `img/` (icon) |
| `tests/` | Unit tests |

---

## Maintenance

| To | Run |
|---|---|
| See the log while running | `run_tracker.bat --console` |
| Run the unit tests | `run_tracker.bat --test` |
| Remake the shortcuts | `.venv\Scripts\python.exe make_shortcut.py` |
| Re-import the old workbook | `.venv\Scripts\python.exe importer.py` (`--reset` wipes movements and gauges first; `--verify-only` re-checks balances) |

Tests and experiments must not touch the live database. Set `FOT_HOME`, `FOT_DB_PATH` and `FOT_CLOUD_ROOT` to
temporary folders, as the unit tests do, and work on a copy taken through the backup API.

### Known limits

- Scanned PDFs cannot be read; there is no text recognition.
- Gauged volumes are read only from NMK, AmSpec and Camin final-report layouts.
- Sharing is plain HTTP inside the company network. The passcode keeps other people out of the data; it does not
  encrypt it.
- Reading a COA's lab, the one-time Excel import, and spotting a location in a deal recap know only the built-in
  list entries, not ones added in Settings.
