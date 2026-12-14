# Scylla — Fuel Oil Operations Tracker

Scylla is the fuel oil desk's operations tracker. It replaces the `Fuel Oil Schedule` spreadsheet: one schedule of
movements with the tank balances beside it, the deal legs and documents behind each row, and flags for what still
needs doing.

It runs entirely on your PC. The database stays on local disk, backups and documents go to OneDrive, and a second
operator can work in it from their own PC.

- [Using Scylla](#using-scylla)
- [How it works](#how-it-works)
- [Maintenance](#maintenance)

---

## Using Scylla

### Starting and stopping

| To | Do this |
|---|---|
| Start | Click the **Scylla** shortcut (Desktop, Start menu, or pinned to the taskbar), or run `run_tracker.bat`. |
| Stop | Close the window. A backup is written on the way out. |
| Stop while sharing is on | **Settings → Quit Scylla**. Closing the window alone leaves Scylla running so the other PC stays connected. |
| Pick up a new version | Quit as above, then start it again. Changes to the screens show on a refresh; changes to the rules or the database need the restart. |

The first run of `run_tracker.bat` creates `.venv` and installs the packages. If the project folder moves, run
`.venv\Scripts\python.exe make_shortcut.py` to remake the shortcuts.

### The six views (plus Calculator)

| View | Key | What it is for |
|---|---|---|
| **Operations Board** | `1` | The schedule: one row per movement, grouped by day, with a column per tank and the closing balance of each day. |
| **Tank Projection** | `2` | Compare tank utilization, turnover and idle days. Check daily balances against limits or enter month-end gauges. Click a tank for its volume, specs and movement history. |
| **Term Contracts** | `3` | Manage term contracts manually (add, edit, archive, remove), set baseline and per-month targets, override a lifting's quota month, split a movement across two deals, shift volume between deals, and schedule new liftings. |
| **COAs** | `4` | Shore tank spec matrix (with freshness vs receipts since sample) plus **Vessels & Barges Quality**: track API, viscosity, sulfur, MCR and metals per delivery (from a COA PDF/email or typed manually), filter by counterparty/grade/dates, and export an analyst `.xlsx` Quality Tracking Sheet. |
| **Charybdis** | `5` | Blending workbench: multi-stream sensitivity previews, Refutas/ASTM D7152 viscosity and OMS flash/pour models, recipe optimization, saved potential blends, and `.xlsx` blend-sheet export (can also pop out to its own window). |
| **Terminal** | `6` | BOSTCO physical **Site map** and **Pipe lanes** schematic, berth/line schedule, pre-arrival readiness gates, cross-terminal Delay Ledger, and Kinder Morgan Portal & Dock Log reconciliation (can also pop out to its own window). |
| **Calculator** *(top bar)* | `C` | Pop-over scratchpad over any view or open movement: convert units by API gravity, density ↔ API, and work out API or viscosity price sliders. Nothing typed there is saved. |

**Reading tank utilization.** Choose a trailing 7, 30 or 90 days. The **From / to** dates control the plot and daily ledger.
Click a trend or change **Through** to end the measurement window on a different day. The dashed line is the
moving average; forecast dates are shaded. Changes compare two complete, consecutive windows.

- **Avg fill** is the average daily closing balance divided by gross safe fill. A change from 50% to 60% is +10 percentage points (pp).
- **Turns** is outbound barrels divided by average stock over the window, not an annual rate. For example, shipping 60,000 bbl while averaging 40,000 bbl gives 1.50 turns. A zero mean or a negative close makes the ratio unreliable, so it is left blank.
- **Idle days** count days without incoming or outgoing volume. Gauge corrections change the balance, not throughput. Figures use actual legs where entered and plans otherwise; the planned amount shown below a total is already included. **Potential** controls tentative movements, not whether a quantity is actual.
- **Active leases** uses the currently active tanks and their combined capacity. It nets internal transfers within each movement. At tank level, a transfer counts as an outflow at the source and an inflow at the destination. This is not Terminal's monthly prepaid inbound allowance.
- History begins with each tank's first gauge or nonzero movement. The fleet starts when all active tanks have history. Short windows show their coverage; the ledger's **Movement days only** filter never removes quiet days from the averages.

**Will another parcel fit?** In **Tank Projection → Parcel check**, choose receive or withdraw, barrels, date and grade. The parcel is placed **after the last movement on the start date**. The parcel range keeps the new balance and every subsequent movement and close between minimum circulation and gross safe fill through the end of the plot. **First fit** is the earliest start date that works for the rest of this period. A recorded gauge supersedes that day's book close, so start after the latest gauge.

When no single active tank of a grade can take the parcel, **Two-tank alternatives** shows same-grade pairs whose whole-barrel ranges can accommodate the split. Preview the quantities and daily checks for both tanks. This is a volume screen only: it doesn't establish quality, compatibility, routing or pumping feasibility, or book a movement.

Select a conflict or a day in the strip to inspect the underlying **Daily book**. This ledger always shows the original schedule, without the hypothetical parcel. Select a tank value for receipts, withdrawals, remaining room and stock above minimum; **Show all tanks** restores the comparison.

**Planning a two-tank blend.** In Charybdis, select a date and target, then choose **A** and **B** in Shore inventory. Set parcel barrels and how much stock to keep (critical heel or minimum circulation). Pick a column to try one of 21 splits, or type a draw in either tank to model that quantity directly. **Fit inventory** adjusts the split to stay within available stock. **Nearest S + V50 fit** looks for a sampled split with full sulfur and viscosity coverage, outside their guard bands and with no known failures. It does not clear missing checks or certify a blend.

**Use split in Studio** opens an unsaved study without scheduling a movement. Choose **Set reference** to compare quality, cost and margin as you edit. **Restore draws** restores quantities only, while the sources, assays, locks, stock limits and volume basis still match. References last only for the current open draft.

**Checking blend quality.** Charybdis keeps potential (TSP), accelerated (TSA), existent (TSE), and unspecified sediment separate. A calculated sediment value covers only the indicated fraction of blend mass; even 100% input coverage is not a tested blend. In a saved blend's lab comparison, record the sample type, actual recipe and COA revision against the frozen forecast. A saved blend used as a new input carries its prediction and coverage, not a new lab measurement. See the [offline 200-7 × 100-16 TSP trial](docs/tsp-pilot/README.md) for what to collect and how to score a nonlinear curve without changing live predictions.

**Exploring a recipe.** In Studio’s **Blend sensitivity** panel, choose a stream and move the preview slider. **One vs. rest** redistributes barrels across the other active, adjustable streams in their current proportions; **Pair exchange** changes only two streams. The horizontal axis is the selected stream’s share of the adjustable barrels, not its percentage of the entire cargo. Read the whole-recipe shares beside the barrels and compare quality and cost at the same split. For a split between sampled points, enter the percentage and choose **Model exact %**. Only **Apply preview** changes the draft; **Undo** restores it. The Excel blend sheet includes the modeled scenarios.

### Editing the schedule

It works like the spreadsheet: click a cell and type. There is no Save button.

- **Enter** saves and moves down, **Tab** saves and moves across, **Esc** cancels, **Ctrl Z** undoes your last change.
- **+ New Movement**, **+ Add row** on a day, or **N** adds a row.
- In a tank column type the barrels: `+` into the tank, `−` out of it (`-45k` works). A new volume is planned
  (yellow); press **A** or **Ctrl Enter** to make it the actual (green).
- The **›** at the start of a row opens the movement panel: deal legs, vessels & barges (with per-barge/vessel COAs and weighted composite specs), laycan, notes, tank allocation, checklist and documents.
- Drag a row up or down by that **›** to show the order the day's operations happen in. A line shows where it will
  go, **Esc** cancels, **Ctrl Z** undoes it. A row stays within its day; change its date to move it to another. A
  new row, a copy, or a row moved in from another day goes after the day's other rows.

| Key | In the schedule |
|---|---|
| `↑ ↓ ← →` | Move the cell cursor |
| `Enter` | Edit the cell; again to save and move down |
| `Tab` | Save and move across |
| `Alt Enter` | New line inside Movement; the next number inside T4 # or Linkage |
| `Delete` | Empty the cell |
| `A` | Tank cell: planned ↔ actual |
| `Ctrl Enter` | Tank cell: save as actual |
| `Ctrl C` | Copy the cell; in T4 # or Linkage, the number you clicked |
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
- Until a movement has its linkage number, the **Linkage** column shows the **trade number** of each deal leg in
  grey, in line with the leg in the Deal cell and without ZS/ZP and the year-month: `ZS261133177410` shows as
  `33177410`, `ZS260619454.006` as `19454.006`. Hover, or click the cell and read the line under the grid, for the
  full numbers. To copy one, click it and press **Ctrl C**: the full number goes to the clipboard (with two legs,
  the one you clicked). Type the linkage in the cell as usual and it takes over.
- A movement can have as many **T4 numbers** as it needs (for example one per tank, barge or grade). In the T4 #
  cell type one per line (**Alt Enter** for the next); in the panel each number has its own box, **+ Add T4 #** opens
  another and **✕** takes one away. The board shows them shortened one above the other; hover for the full numbers, or
  click one and press **Ctrl C** to copy it in full. Any T4 nomination or document naming any one of them matches the
  movement.
- A movement can have as many **linkage numbers** as it needs, for example one per grade or one for product in
  transit. In the Linkage cell type one per line (**Alt Enter** for the next); in the panel each number has its own
  box, **+ Add linkage** opens another and **✕** takes one away. The board shows them one above the other. A
  document that names any one of them is matched to the movement.

**Quantities**

| Unit | Means | Default barrels |
|---|---|---|
| `BBL` | Barrels | 1 |
| `KB` | Thousand barrels | 1,000 |
| `MT` | Metric tons | From the API conversion table: 6.3473 bbl/mt for HSFO (11 °API), 6.7482 for everything else (20 °API) |
| `CARS` | Rail cars | 550 per car |

So 7,000 MT of LSFO counts as 47,237 bbl. The figure is saved on each deal leg and can be overridden there.

On a leg in metric tons, type the cargo's **API** and the barrels per metric ton come from the table at that API
instead of the default (18.9 °API gives 6.6992). If a shore tank or any vessel/barge on the movement has a certificate
(or manual API/SG entry), each API—plus the volume-weighted delivery **Composite** API when multiple barges are on the
move—is offered as a button beside the leg; it is never filled in by itself. Empty the API box to go back to the default,
or type your own bbl/mt, which clears the API. Legs entered before the table was added keep the figure they had.

**Deal indicators, Platts spec check & price sliders.** Every deal leg has a **Platts** box plus three slider boxes
(**API slider**, **Viscosity slider** and **Flash slider**). Ticking any of them displays compact indicators pinned to
the far right side of the **Movement** column (`Platts` in teal and `A`, `V`, `F` or combinations up to `A+V+F` in
purple), keeping the Deal column uncluttered. On an outbound **Platts** `SELL` leg, Scylla automatically checks both the
pre-load outbound shore tank COA(s) (including Refutas-blended multi-tank draws, Platts's May 2022 0.5%S Marine Fuel
hand-blend rule, mandatory TSP, and whether fresh oil entered the tank after its COA sample date) and any loaded
vessel/barge COAs against the Platts Americas specification (`LSFO`/`VLSFO` → USGC Marine Fuel 0.5%, `HSFO` → USGC HSFO
RMG 380, `CUTTERSTOCK` → USGC LCO, or an explicit **Platts spec** override such as `FO No. 6 1.0%S` or `Slurry Oil`).
If a cargo is off-spec or near-spec, the `Platts` badge turns red or amber (`Platts !`), an alert appears in **Flags**
and **To Do**, and the Movement Drawer shows a side-by-side **Platts spec check** scorecard; any parameter covered by a
ticked slider (`api_slider`, `visc_slider`, `flash_slider`) is downgraded from an off-spec alert to a slider note.
Ticking an API/viscosity slider also adds a **Work out slider →** button in the movement panel that opens **Adjustments**
pre-filled with the cargo's API/viscosity and volume, and once the movement's date has passed, any ticked slider adds a
To Do line to work the adjustment out.

**Incoterms 2020.** Every commercial Incoterm 2020 rule is built in (`FOB`, `FAS`, `CFR`, `CIF` for vessel and barge;
`FCA`, `CPT`, `CIP`, `DAP`, `DPU`, `DDP`, `EXW` for any transport mode, plus `N/A` for internal legs), each with its own
badge colour and hover summary. Both the movement checklist and the **To Do** tab divide actions between **Us** and
**Waiting** according to the rule:

- **Origin / buyer-chartered (`FOB`, `FAS`, `FCA`, `EXW`)** — buyer nominates the vessel or carrier (`EXW`: buyer also
  arranges loading and export clearance); seller handles terminal release/nomination and loadport COA (72 hours before
  laycan on a Platts-window sale).
- **Seller-paid freight, risk at load/origin (`CFR`, `CIF`, `CPT`, `CIP`)** — seller books and nominates the vessel or
  carrier, handles loadport nomination, COA and loadport inspection, plus Clause C insurance on `CIF` and Clause A
  insurance on `CIP`; buyer clears the discharge dock/track and discharge inspection, bearing transit risk from loading
  or first-carrier handover.
- **Delivered / destination risk (`DAP`, `DPU`, `DDP`)** — seller nominates transport and bears transit risk to
  destination (`DPU`: seller also unloads/discharges; `DDP`: seller also clears import customs and pays duties); buyer
  clears the receiving dock/track and appoints the inspector.
- If a sea-only rule (`FAS`, `FOB`, `CFR`, `CIF`) is put on a rail or non-waterborne move, the movement checklist notes
  the matching multimodal rule (`FCA`, `CPT`, `CIP`). Recap emails and PDFs read all 11 codes, spelled-out titles, and
  common shorthands (`C&F`/`CNF` → `CFR`, `DAT` → `DPU`, `DES` → `DAP`, `Ex-Works` → `EXW`).

### Stages

| Stage | Reached when |
|---|---|
| **New Deal** | Deal legs logged, quantities entered |
| **Confirmed** | Tank assigned (BOSTCO only, and not needed with a buy and a sell) |
| **Nominated** | Transport named, inspector appointed, T4 # assigned (BOSTCO) |
| **In Progress** | Shore actuals entered on every tank leg |
| **Actualized** | Linkage confirmed and the inspector's final report on file |

You set the stage yourself. When a row has everything the next stage needs, Scylla offers the step. The panel shows
exactly what is still missing.

### Colours and flags

- **Yellow** — planned volume, or still to fill in (TBN, T4 #, linkage). **Green** — actual recorded.
- **Orange** — LSFO. **Blue** — HSFO.
- **Red** — over gross safe fill. **Amber** — under minimum circulation.
- Type, location, incoterm and inspector colours follow the Excel schedule; see **Colour key** above the grid.

| Flag | Shows when |
|---|---|
| Tank limit | Right after the movement, a tank on it stands over gross safe fill or under minimum circulation. The day's rows are taken in the order they are in, so a tank that goes over during a day is flagged on the row that takes it over, even when a later row brings it back by the close. Drag the rows into the order things happen in; the flag follows. The tank's card at the top warns of it too. |
| `≠ 7,237` (Not balanced) | What comes in (bought, or out of a tank) and what goes out (sold, or into a tank) are more than 5% apart. The number is the barrels in between; hover for both sides. Not shown once the movement is Actualized, since delivered barrels rarely match the nomination. |
| No tank | A BOSTCO movement at New Deal or Confirmed has no tank leg and does not have both a buy and a sell |
| To do | A past movement is missing its linkage, an actual volume, or the final inspection report |

**Needs action** counts each movement with a warning or blocker once, even if it has several flags.
Click it or an individual flag above the grid to filter across all dates. Click again to clear that filter.

The tank drawings show today's closing balances as a percentage of gross safe fill. The dashed line marks
minimum circulation. The forecast below each balance also checks intraday limits. Click a tank to filter
the schedule or click it again to return to all tanks.

### Following one BOSTCO movement
1. **Start from the lifting.** Open its deal leg from Term Contracts or match the recap to the existing movement. Its quota month is a commercial choice; the physical date drives inventory.
2. **Allocate and nominate.** The tank row shows the balance immediately before and after this movement, including earlier movements that day. Select the balance to inspect its projection. Review changes in Charybdis before applying planned draws. At nomination, check the shore sample or the named cargo certificate: a predicted blend is not a lab result.
3. **Record what happened.** The import receipt separates linked evidence, changed fields and items requiring review. An unresolved difference is not a new accepted timestamp. Hose-off, vessel departure and shore-line clearance are separate events; a delay recorded on the movement also appears in Terminal.
4. **Close and reconcile.** Follow the movement’s outstanding actuals, linkage, final report and per-leg settlement. Select a tank in month-end reconciliation to trace signed plans, actuals and gauge resets, then use **Back** to return to the same month. Inspecting the trace does not post a gauge.

### To Do

The **To Do** tab lines up what every movement still needs, one line per action, in the order it is needed:
Overdue, Today, Tomorrow, This week, Later, and To close out.

| When | What is listed | Needed by |
|---|---|---|
| Before the move | Deal leg and quantities, tank, transport, inspector, T4 # (BOSTCO) | The laycan start, or the movement date if no laycan is set |
| Before the move, from the incoterm | COA to the buyer; terminal nomination on a Platts-window deal; who nominates the vessel, clears the dock and appoints the inspector | The day before laycan for the COA; 72 hours before for a Platts-window nomination |
| Before the move | A tank over or under its limit, volumes that don't balance | The movement date |
| After the move | Shore actuals, the inspector's final report, linkage | Shown with the days since it moved |
| After the move | "Work out the API adjustment" / "Work out the viscosity adjustment" / "Work out the flash point adjustment", for each deal leg with that slider box ticked | Stays until it is ticked off, or the box is unticked |

- **Us** means it is ours to do; **Waiting** means the counterparty has to act. That comes from the incoterm on the
  deal leg, so set one. The buttons at the top show only one or the other.
- Click an action to open its field, tank, parcel or deal leg over the list. Closing the movement returns to the same filter. The movement header prioritizes unresolved flags, then the earliest due action, and shows who owns it.
- For what Scylla cannot see, such as a COA you have sent, click the **✓** at the start of the line to tick it off.
  It leaves the list and the counts; **Undo** on the message puts it straight back.
- **Done** at the top shows the ticked-off lines with who ticked each and when; click a ✓ there to put its line
  back. A ticked-off line stays off for that movement until it is put back, for both operators.
- Ticking a line off changes nothing else: a tank-limit or not-balanced flag still shows on the board, and the
  movement's checklist still shows what is missing.
- Movements before the "Track open paperwork from" date in Settings are left out.

**BOSTCO closeout** requires evidence: a completed pumping milestone, all shore legs actual, a final report, or an operator-set In Progress/Actualized stage on or after the scheduled day. A late nomination without those signals stays open for execution. A bookout does not need a transport, tank, inspector or T4.

**Documents with no movement** appear alongside the list only when there are any, with **Auto-Match** to suggest the
movement each belongs to.

### Term Contracts

The **Term Contracts** tab (`3`) manages term purchases and sales by **Counterparty · Grade** (with optional stem/reference codes):

- **Active book** covers all active contracts for the quota month, even when the list is filtered. Lifted and scheduled use known nominations, not actual shore quantities. Short and over show the distance to target only on contracts outside tolerance; they never offset one another. **Review** isolates contracts missing a target or nominated quantity. Select a total to see the relevant contracts.
- **6 months** compares nominated barrels with each month's target. Select a cell for the liftings counted in that quota month. Physical movement dates can differ. **Check tanks** takes an open purchase or sale to a 30-day receipt or withdrawal check, starting today or the first of a future month.
- **Commitments & tolerance** — set a baseline monthly volume (in `KB`, `MT`, `BBL` or `CARS`), optional contractual
  tolerance (`± %`), start/end months, and per-month target overrides. Click a target to change only that month; expand the contract for the base rate and lifting actions. The scheduling dialog previews the effect of the nominated quantity on the chosen quota month.
- **Liftings & allocation tools** — inspect every linked movement for the selected month, override which quota month a
  late or early lifting counts toward, schedule a new lifting directly from the contract, split a single movement across
  two deals, shift volume between deals, or export the view to `.xlsx`.

### Emails and PDFs

Save the email from Outlook (drag it to the desktop) or take the PDF/CSV itself, then drop it on the board or use
**Read email / PDF…**. Scylla shows what it read and what it would change. Nothing changes until you confirm.

| Document | What it offers |
|---|---|
| Deal recap | A pre-filled New Deal movement, or the differences from the one already scheduled |
| T4 nomination (`T4 Nom` & `T4 Major Version Change Nom`) | The T4 #, planned tank legs, inspector, nomination timestamp, and the move to Nominated |
| Inspector update / final report (NMK, AmSpec, Camin) | Operation dates, sub-day milestones, gauged shore-tank GSV actuals (moving to In Progress), quoted rate caps, and cited shorelines/delays |
| BOSTCO Line Segment CSV | Idempotent import of Kinder Morgan SCADA line-segment transitions into the **Terminal → Portal & Dock Log** reconciler |

- **Transport4 safeguards** — guards against `Re:` reply-thread emails (so follow-up chatter does not masquerade as a
  fresh Transport4 notice), extracts third-party tank numbers on cross-customer transfers, and detects vac-truck / PTO
  nominations (assigning `NO_LINE` so no BOSTCO pipeline is occupied).
- **Inspector report extraction** — separates vessel release/departure (`departed_at`) from shore line strip / tank
  closeout (`line_cleared_at`), pulls quoted vessel/shore rate caps (`vessel_rate_cap_bph`), reads named shorelines
  (flagging BOSTCO 101 discrepancies such as a 12" VGO citation against BOSTCO's 20" VGO line), tags noted delay
  categories (weather, berth wait, tank-switch/storage stops), and warns on subject-vs-body reporting-month mismatches
  before anything is applied.

A scanned PDF has no text and cannot be read. Every file is also filed against its movement, so it can be opened from
the panel later.

### COAs

The **COAs** tab (`5`) has two views switched at the top, plus a **Not yet filed** tray whenever unfiled COA/COQ files are waiting:

- **Shore Tanks** — drop or file a tank certificate to read the tank, sample date, lab and specs. Each shore tank column
  shows its latest specs, sample age, and freshness against receipts into that tank since the sample was taken. Shore
  tank certificates can optionally be linked to (or unlinked from) a delivery movement.
- **Vessels & Barges Quality** — tracks per-delivery vessel and barge objects (`BARGE` / `VESSEL`) and cargo quality
  across receipts and deliveries:
  - **PDF/email reading or manual entry** — drop a COA onto a unit card in the movement panel or onto the **COAs** tab,
    or click **+ Manual Specs…** to enter figures without a file (accepts analyst shorthands such as `MCR`, `CCR`, `V`,
    `Ni`, `Na`, `Fe`, `Al+Si`, `Visc 50C` and `<0.50` limits). Reads multi-lab layouts including AmSpec, Bureau Veritas,
    Camin Cargo (US & LatAm), Intertek, SGS, Saybolt, and NMK (including positive chemical detections on ASTM D-7845
    GC-MS screens).
  - **Multi-barge composites** — multi-hull certificates (such as `KIRBY 27771 / KIRBY 29701B`, `MMLP 327 / MMLP 328`,
    `WEB 222 / WEB 224`, `EMS 3031 / EMS 3032`) offer a 1-click option to create/update separate barge objects sharing
    the certificate or save as one combined tow. Inside a movement, **+ From Transport** seeds vessel/barge cards from
    the `Transport` text and computes a volume-weighted delivery composite (blending API via SG, weighting specs by
    parcel barrels, and summing uncensored metals without double-counting `Al` + `Si` vs `Al+Si`).
  - **Manual movement re-linking** — click any row in **Cargo Quality Tracking**, any shore tank COA, or any file in
    **Not yet filed** to manually assign, switch, or unlink its movement (moving any attached COA file in the vault
    automatically).
  - **Dual °F / °C temperatures** — every temperature metric (`Flash point`, `Pour point`, `Cloud point`, `Aniline point`,
    or any spec entered in `°F`/`°C`) displays its reported reading with the converted `°C` or `°F` value in smaller grey
    text beside it across the Shore Tank matrix, Cargo Quality Tracking table, Movement Drawer unit cards, Tank Detail
    history, and COA dialogs, and exports as separate `Flash (°F)` / `Flash (°C)` and `Pour (°F)` / `Pour (°C)` columns
    in Excel.
  - **Copy COA to Outlook (`Ctrl V`)** — every COA row, tank column, waiting file and certificate dialog has a **Copy**
    button beside **Open**. On the host PC it puts the PDF/file onto the Windows clipboard as a native file copy, so
    pressing **Ctrl V** inside an Outlook email attaches the certificate directly.
  - **Filtering, Adjustments & `.xlsx` Quality Sheet** — filter by counterparty (e.g. tracking MCR and metals across
    Marathon turnaround barges), grade, buy/sell, carrier type and date range with live weighted-average and min/max
    summary cards; send any row's API/SG/viscosity and parcel volume straight to **Adjustments** (`Adjust →`); or click
    **⬇ Export Quality Sheet (.xlsx)** for an unlocked, chronological analyst workbook ready for charting and pivot tables.

### Calculator (`C`)

Calculator opens over any tab or movement. Opening it with `C` keeps your scratchpad; opening a new settlement task starts a fresh worksheet for that deal leg. If more than one parcel could apply, choose the evidence or enter final figures manually. For split contracts, the suggested quantity is the **leg’s nominated barrels**, not the whole cargo. Check final barrels, prices and slider terms before using the result. Nothing typed here is saved.

- **Convert by API** — type an API gravity or a specific gravity (either fills the other) and a quantity in mt, bbl
  or kb. It gives the specific gravity, pounds per gallon, barrels per metric ton, and the quantity in barrels and
  metric tons. The figures are the desk's API conversion table, worked out for any API rather than looked up:
  SG = 141.5 ÷ (131.5 + API); lb/gal = SG × 8.32828; bbl/mt = 2204.62125 ÷ (lb/gal × 42).
- **API adjustment** — average price, premium, quantity, and the contract and actual API. The price moves with
  actual SG ÷ contract SG: adjusted price = (average + premium) × that multiple, and the total settlement is the
  quantity × the adjusted price. Each SG is filled in from its API; type over one to use another figure, and a note
  shows what the table gives.
- **Viscosity adjustment** — average price, premium, quantity and the actual viscosity, against a slider in
  $/bbl per cSt: added below the contract viscosity, deducted above it, at the exact reading. It starts from base
  60 cSt (below: 0.045 to 45, 0.07 to 30, 0.12 to 20, 0.18 beyond; above: 0.03 to 75, 0.02 to 100, 0.01 beyond).
  Change the base, the bands and the rates to the deal's own; empty a band's "to" box for one flat rate from
  there on. **Reset slider** puts the starting one back.

### Terminal (BOSTCO)

The **Terminal** tab (`7`, or popped out at `?popout=terminal`) models physical execution at BOSTCO alongside a
cross-terminal **Delay Ledger** and Kinder Morgan **Portal & Dock Log** reconciliation.

#### BOSTCO Flow & Schedule

Two switchable interactive map views share the same day scrubber, **One day** / **14 days** scope, active-flow chips,
tank-reach explorer, and contextual inspector, paired with berth/line swimlanes:

- **Site map** (`static/js/terminal_site_map.js`) — graphical map mimicking the physical BOSTCO footprint: Houston Ship
  Channel, Area 1 island, Areas 2–7, all 62 circular tanks with Gunvor's 6 tanks highlighted, Bridges 1–6, Manifolds
  `M1–M12`, the Rail rack, Ship Docks 1–2, Barge Docks 1–3, and live animated oil flows along the spine.
- **Pipe lanes** (`static/js/terminal_flow_map.js`) — west-to-east pipe-by-pipe lane schematic showing every line from
  each tank's manifold out to its dock, transfer tank, or rail rack.

**Physical BOSTCO topology & execution engine** (`app/bostco_topology.py`, `app/bostco.py`):

- **West→east spine** — `M10–M9` (Area 5) → `M8–M6` (Area 4) → `Bridge 6` → `M5–M4` (Area 3) → `Bridges 5–4` → `M3–M1`
  (Area 1 island) → `Bridges 3/2/1` out to `BD1`, `SD1/2`, and `BD2/3`.
- **Lines & service segregation** — 16" barge lines (`1A/1B`, `2A/2B`, `3A/3B`, with `1A` and `3A` LSFO-only), 36"
  ship lines (`36" B → SD1`, `36" A → SD2`), 12" LSFO ship line (`SD12_SEG`), 20" Area 1 VGO/FO ship line (`SD12_20`),
  16" segmented transfer line (`SPINE_XFER`), and 12" rail lines (`M8–M5` only; cannot reach Area 1), plus `NO_LINE`
  (in-pair jumpers and vac-truck PTOs), jumpered `BD1A → SD2` ship loads, and internal transfers routed over idle dock
  lines.
- **Dock limits** — `SD1` (`870' × 150' × 41'`), `SD2` (`900' × 165' × 41'`), `BD1/2/3` (up to 4 barges each), and
  `Rail` (24 working spots, Mon–Fri UP spotting).
- **Operating rules** — deck line-strip durations (3–4 h on ≤20" lines, 4–6 h on 36" lines) feeding a FIFO stripper
  queue (`A/B ×2` common, `C ×1` LSFO-only), paired-tank cargo and strip/circulation pump sharing, 4 h inbound
  settling, and size-matched dock-log planning rates with an optional per-movement `vessel_rate_cap_bph`.
- **Pre-arrival readiness gates** — checks T4/BOSTCO order status, compartment-level ASTM D5705 vapour H₂S, 24 h
  pre-arrival documentation cutoff, barge fleet order, ship LOA/beam fit (with COFR and low-manifold hose/reducer
  reminders), receiving-tank headroom, and rail working spots / active-tank checks.

#### Delay Ledger & Portal / Dock Log Reconciliation

- **Delay Ledger** — logs structured operational holds and delays across every Scylla location (with TSA Contract
  24-0019 / Amendment No. 9 guardrails and 1× shell throughput tracking at BOSTCO) and exports an unlocked `.xlsx`
  delay, milestone, and portal-audit workbook via **Export Delay .xlsx**.
- **Portal & Dock Log** (`app/bostco_dock_log.py`, `app/bostco.py`) — keeps portal berth position (such as `BARGE DOCK
  1A`) distinct from the physical pipe line used:
  - **Historical Dock Scheduler** — paste raw portal table text to store rows idempotently, auto-match to Scylla
    movements, backfill sub-day milestones and inspectors, and feed size-matched observed pumping rates back into
    planning.
  - **SCADA Line Segment CSV** — import Kinder Morgan Line Segment CSV exports (`Line Segment`, `ALT Product`,
    `Order #`, and packed-line status transitions) to reconcile actual pipeline usage against scheduled orders.

### Settings

- **Paths and timing** — where the database and the cloud folder are, how long after an edit the backup runs, how
  many days of backups to keep, and the date from which open paperwork is tracked.
- **Tanks** — grade, safe fill, minimum circulation and rates of each tank.
- **Lists** — add your own locations, inspection companies, movement types, grades, incoterms and document types.
  They appear in the drop-downs straight away, in slate grey. One you added can be removed while nothing uses it.
  Stages, buy/sell/internal and units are fixed.
- **Share with another PC** — see below.
- **Restore** — bring back a cloud backup. The current database is copied to `Backups\PreRestore` first.
- **Quit Scylla** — stops Scylla while sharing is on.

A new movement type behaves like a vessel or barge (needs a transport name and a final report). A new location needs
no T4 # or tank; those rules belong to BOSTCO. A new grade counts as low sulphur.

### Two operators

**Settings → Share with another PC** lets a second operator open Scylla in a browser on their own PC, at the address
shown there, with their name and a passcode.

- Their changes appear within a few seconds and the row flashes blue. An open movement shows who changed it last.
- If you both change the same field, the second save shows both values and asks which to keep.
- The database stays on the first PC, which must be on, awake and on the company network or VPN.
- Settings, Lists and Restore stay on the PC that holds the database.

### Backups and the Excel snapshot

- A copy of the database goes to OneDrive about a minute after your last edit, and when Scylla stops. The status in the
  top bar shows the last backup; click it (or **Ctrl S**) to back up now.
- One copy per day is kept for 30 days.
- After each backup, and on **Export .xlsx**, Scylla writes `Fuel Oil Schedule - Latest.xlsx` for the team (including
  the schedule, tank projection, term contracts, and `Vessel & Barge COAs` sheets). That team snapshot is protected
  read-only so changes are not made there by mistake; for ad-hoc charting and analysis, export unlocked `.xlsx`
  workbooks directly from **COAs → Vessels & Barges Quality** or **Term Contracts**.

---

## How it works

### Shape

```text
Scylla shortcut ─► run_tracker.pyw ─► local web server (FastAPI) ─► SQLite database on local disk
                        │                    ▲
                        └─► Edge app window ─┘        backups, documents, Excel snapshot ─► OneDrive
```

- **No installer and no build step.** Python 3.14 in `.venv`, a plain HTML/CSS/JavaScript front end served as files,
  and Microsoft Edge opened as a window without browser controls.
- **Local first.** The server listens only on this PC (`127.0.0.1`, a free port chosen at start). With sharing on it
  listens on the company network on a fixed port (8765 by default) and other PCs must sign in.
- **One copy running.** Starting Scylla again while it is running just opens another window onto it.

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
| `tanks` | Each tank's grade, gross and net safe fill, minimum circulation, critical heel, rates, lease/throughput metadata, and allowed BOSTCO corridors |
| `movements` | One row of the schedule: date, type, location, stage, transport, T4 #, linkage, inspector, laycan, notes, plus sub-day milestones, BOSTCO corridor, and optional `vessel_rate_cap_bph` |
| `deal_legs` | Buys, sells and internal legs of a movement: counterparty, trade #, grade, incoterm, quantity, unit, bbl per unit, the API it was taken at, Platts spec override, the three slider boxes, order |
| `tank_legs` | Barrels into or out of a tank on a movement: planned, BOL, actual |
| `gauges` | Month-end gauge readings and their gain or loss against book |
| `documents` | Filed emails and PDFs, their type, and the movement they belong to |
| `coas` | Specs read from a shore tank certificate, for a tank and sample date |
| `delivery_units` | Per-delivery vessels, barges, rail, trucks and transfers: unit name, parcel barrels, sample date, lab, optional COA document link, cargo specs, notes, order |
| `list_entries` | Entries added to the drop-down lists in Settings |
| `term_contracts` | Term contracts: side, counterparty, grade, incoterm, standard monthly volume, tolerance, start/end months, archived flag, notes |
| `term_months` | Per-month target volume overrides and notes on a term contract |
| `todo_done` | Lines of the To Do list ticked off by hand: the movement, the line, who and when |
| `blends`, `blend_components` | Charybdis saved potential blends, templates, scheduled blends, component recipes, and lab backcasts |
| `movement_delays` | Structured operational delay and hold records across all locations (category, lost hours, H₂S, TSA clause, cost exposure) |
| `bostco_dock_logs` | Idempotent Kinder Morgan Historical Dock Scheduler records matched to movements for milestone backfill and observed-rate rollups |
| `bostco_line_events`, `bostco_import_batches` | Deduplicated Kinder Morgan SCADA Line Segment CSV transitions (`Line Segment`, `ALT Product`, `Order #`) and import batches |

Balances, flags, checklists, reminders and the To Do list are not stored. They are worked out from these tables each time a view
loads, which is fast because the data is small.

### Upgrades

The database carries a schema number (currently 17). At start, and after a restore, Scylla compares the database with
what the code expects, takes a copy into `PreUpgrade` when rebuilding tables, and applies the missing steps in one
transaction: all of them or none.

### Code map

| Path | What it does |
|---|---|
| `run_tracker.bat`, `run_tracker.pyw` | Desktop launcher: starts the local server, opens the Edge app window, stops on close |
| `run_server.py`, `Dockerfile`, `docker-compose.yml` | Headless multi-user server launcher (`FOT_SERVER_MODE=1`) and container deployment |
| `make_shortcut.py` | Makes the Scylla shortcuts with the icon and taskbar identity |
| `importer.py` | One-time import of the Terminal sheet of the old workbook (opened read-only) |
| `app/api.py` | Every request the screens make |
| `app/domain.py` | Tank projection, flags, stage checklist, balance check, the To Do list, term contracts |
| `app/db.py` | Schema and upgrades |
| `app/constants.py` | Built-in lists, default conversions, the API conversion formulas, identifier patterns |
| `app/lists.py` | The lists that can be added to in Settings |
| `app/mailread.py`, `app/intake.py` | Reading emails and PDFs (recaps, T4 nominations, inspector updates/final reports), and working out what they would change |
| `app/coa.py`, `app/platts_specs.py` | Reading shore tank and delivery COAs, metals/API blending, composite stats, and Platts Americas specification checks |
| `app/blending.py` | Charybdis blending engine: Refutas/ASTM D7152 viscosity, OMS flash/pour models, sensitivity sweeps, and LP optimizer |
| `app/bostco_topology.py` | Physical BOSTCO layout: west→east spine, manifolds `M1–M12`, bridges, line segments, dock limits, and operating rules |
| `app/bostco.py` | BOSTCO execution engine: corridor scheduling, stripper queue, readiness gates, SCADA Line Segment CSV reconciler, and delay ledger |
| `app/bostco_dock_log.py` | Kinder Morgan Historical Dock Scheduler paste parser, movement matcher, milestone sync, and size-matched observed-rate rollups |
| `app/vault.py` | Filing and relocating documents under the cloud folder |
| `app/backup.py`, `app/export_xlsx.py` | Backups, restore, the team Excel snapshot, and unlocked Quality / Blend / Delay `.xlsx` exports |
| `app/sharing.py` | Sign-in for the second PC, and the feed of recent changes |
| `app/config.py` | Paths and settings |
| `static/` | The screens: `index.html`, `css/`, `js/` (one module per view or concern), `img/` (icon) |
| `static/js/convert.js`, `static/js/adjust.js` | The Calculator modal (`C`): unit conversion and price-slider arithmetic, running client-side over any view |
| `static/js/charybdis.js` | The Charybdis blending workbench (with `charybdis_visuals.js` and `charybdis_modals.js`) |
| `static/js/terminal.js`, `static/js/terminal_site_map.js`, `static/js/terminal_flow_map.js` | The Terminal tab: graphical BOSTCO Site map, west-to-east Pipe lanes schematic, berth schedule, Delay Ledger, and Portal & Dock Log views |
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

---

## Running on a Company Server

Scylla can run on a Linux Docker host, a Linux VM, or a Windows Server VM (`FOT_SERVER_MODE=1`) while keeping local
desktop mode (`run_tracker.bat`) intact.

### Quick start (Docker Compose)

1. Copy `.env.example` to `.env` and set `FOT_PASSCODE` (plus an optional `FOT_ADMIN_PASSCODE` if you want Settings,
   Tank limits, Lists, and Backup Restore restricted to admins).
2. Migrate existing data (optional): copy `Backups/tracker_latest.db` to `./data/db/tracker.db` and copy `Documents/`
   into `./data/storage/Documents/`. Because document paths are stored relative to the storage root, every filed PDF,
   `.msg` email, and COA works without path changes.
3. Start the server:
   ```bash
   docker compose up -d --build
   ```
4. Put your internal HTTPS reverse proxy (Nginx, IIS, Caddy) in front of `127.0.0.1:8765` with max upload body size
   set to `50M` (`client_max_body_size 50M`). Health checks can poll `GET /api/health`.

### Quick start (Bare Linux or Windows VM without Docker)

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt          # Windows: .venv\Scripts\pip install -r requirements.txt
python run_server.py --set-passcode "your-team-passcode" --set-admin-passcode "your-admin-passcode"
python run_server.py --host 127.0.0.1 --port 8765
```

- **Keep `--workers 1`:** `run_server.py` pins Uvicorn to a single worker process because the live change feed,
  backup engine, and sign-in guard coordinate state in memory alongside SQLite WAL.
- **Keep `tracker.db` on local SSD:** Live SQLite WAL files must sit on local VM disk, never on an SMB/NFS network share.
  `FOT_STORAGE_ROOT` (`Documents/`, `Backups/`, and `Fuel Oil Schedule - Latest.xlsx`) can live on either a backed-up
  local volume or a mounted corporate file share.
- **Pushing updates:** Commit and push to your server repo, then run `git pull && docker compose up -d --build` (or
  restart the VM service). Startup automatically snapshots `tracker.db` into `PreUpgrade/` before any schema upgrade,
  and open browser tabs automatically refresh once no cell is mid-edit.

### Known limits

- Scanned PDFs cannot be read; there is no text recognition.
- Gauged volumes are read only from NMK, AmSpec and Camin final-report layouts.
- Sharing is plain HTTP inside the company network. The passcode keeps other people out of the data; it does not
  encrypt it.
- Reading a COA's lab, the one-time Excel import, and spotting a location in a deal recap know only the built-in
  list entries, not ones added in Settings.
