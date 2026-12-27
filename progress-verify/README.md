# Site checks (progress-verify)

Two things in one program that runs on your own computer:

1. **Camera rules.** It watches CCTV and sends an alert, with a picture, when a rule
   you set is broken.
2. **Paperwork checks.** It finds the terms in a contract, compares bills, progress,
   test results and invoices with the records, and says what does not add up.

It helps a person check. It does not replace one.
Separate from the mail server in the folder above; it shares nothing with it.

**State:** not yet used on a live job or your own cameras. Use it beside your usual
checks until its alerts and figures have proved right for a few weeks.

## Start

Needs Python 3.10 or newer and, for the first start, the internet.

On Windows, double-click **`Start.bat`**. The first time, and after an update, it
sets itself up. Then it opens the screen. To have it start by itself when you sign
in, double-click **`Start with Windows.bat`** once (again to turn that off).
If it says a part could not start with "DLL load failed", install the Microsoft
[Visual C++ Redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe).

Anywhere else:

```bash
pip install -r requirements.txt
python -m progress_verify setup   # downloads the person detector, once
# add --helmets to fetch the helmet and vest checker now, instead of when a rule first needs it
python -m progress_verify serve
```

The screen opens at `http://127.0.0.1:8765/`. Only the computer it runs on can open
it. Everything it saves is in the `progress-verify-data` folder in your home folder.

## Cameras and rules

1. **Cameras and rules → Add a camera.** Give it a name and its address, and pick a
   ready-made set (building site, poultry shed, shop) if one fits.
2. **Take a picture now**, to see that the address works.
3. For each rule, set its hours, and **draw its area** on the picture if it is about
   one place. Rules about birds, feed or a dust net also need **teaching**: click a
   few places that are the thing and a few that are not, and check the red colour.
4. **Phone alerts and settings:** set up Telegram or email and send a test message.
5. **Start watching.** It takes up again by itself after a restart of the program.
6. Mark each alert **Real** or **False alarm**. The daily report counts them, which
   is how you find out whether a rule can be trusted.

### Camera addresses

Most network cameras and recorders give an address starting `rtsp://`. These are the
usual forms (not tried here; your camera's manual is the authority):

```
Hikvision:       rtsp://user:password@192.168.1.64:554/Streaming/Channels/102
Dahua, CP Plus:  rtsp://user:password@192.168.1.64:554/cam/realmonitor?channel=1&subtype=1
```

Both of these are the smaller "sub stream", which is easier on the computer. Make a
separate viewing user on the camera, with a password of letters and digits: symbols
such as `@` in an address can stop it working. An `http://` snapshot address, a
webcam number, a video file or a folder of pictures also work.

### The rules

| Rule | Alerts when | Examples |
| --- | --- | --- |
| Nobody should be here | a person, vehicle or animal is seen in the area, in the set hours | site after dark, shed at night, shop after closing |
| Someone must come here | nobody is seen within the set hours, or for so many minutes | feeding round, watchman round, counter left empty |
| Not more than so many people | more people are in the area | a room or pit with a limit |
| Something must keep moving | nothing moves in the area for so many minutes | anti-smog gun, conveyor |
| Helmet and vest must be worn | someone in the area is without a safety helmet, a high-visibility vest, or either, as you choose | building site, work zone |
| How much of the area something fills | more, or less, than a set share | birds piling in a corner, dust net taken down, open feed tray empty |
| Much less movement than usual | over half an hour there is less than half (or your share) of the movement this camera usually shows at that time of day | a flock that is unwell, too hot, or without light |

Every camera is also checked for being off, stuck, black, blurred or moved.

- "Someone must come here" only knows that a person was there, not that the work was
  done.
- For birds piling up, draw the area over the corner where they pile, watch a normal
  day (the screen shows the share now), then set the limit above what you see.
- "Much less movement than usual" says nothing for its first three days: it is
  learning. Draw its area over the floor where the birds are, leaving out fans and
  swinging things. "Usual" follows the last seven days, so a slow decline does not set
  it off; the daily summary gives each day's movement as a share of the usual. It is a
  reason to go and look, not a finding that birds are sick.
- "Feed running out" works only where the camera can see the feed itself, as in an
  open tray or trough. It cannot see inside a closed feeder.
- "Something must keep moving" has not been tried on a real machine: switch yours off
  once and see that the alert comes. A fast fan can look the same in every picture.
- The helmet and vest check needs people seen reasonably close: at least about a sixth
  of the picture's height. It alerts when two of three checks, about five seconds apart,
  find someone without. The first time, it downloads its checker (209 MB).
  It misses some bare heads, and a cap or hood can fool it: it helps a supervisor, it
  is not a safety system.
- Night rules need cameras with night vision. A black picture is reported as a fault
  and not judged.
- Teaching goes by colour and texture. A night-vision picture has no colour, so check
  what a taught thing finds at night before relying on a night alert.

### Keeping it running

- Keep the computer on and plugged in. It asks Windows not to go to sleep while
  cameras are being watched; closing a laptop lid may still put it to sleep.
- It watches only while the program is running. If the program crashes or is ended,
  `Start.bat` starts it again; closing its window stops it for good.
- If something stops the rules being checked (no detector, a full disk), the camera's
  page says so and your phone is told, at most once an hour.
- The **daily summary** on your phone lists the alerts, the rounds done, and how long
  each camera was watched. If it does not arrive, look at the computer.
- One look takes about a tenth of a second on a 4-core test computer. With many
  cameras, or a slow computer, raise "seconds between looks".

## What it was tested on

| Test | Result |
| --- | --- |
| Finding people on 734 dark photographs ([ExDark](https://github.com/cs-chan/Exclusively-Dark-Image-Dataset); photographs, not CCTV) | Normal setting: someone found in 89% of the pictures with people; a false "person" in 7% of those without. Stricter: 81% and 3% |
| 21 real chicken-shed CCTV clips, 16 minutes, no people in them | No false camera-fault alarms. Stricter setting: no false "person" alert. Normal setting: false alerts on 5 clips, hens taken for people |
| The same shed, birds taught by clicking | Sensible in even light. In hard sun, shadows are counted as birds and the figure reads high |
| Movement of birds, on the same clips | Short clips from one camera differed by up to about 1.8 times. A grainy picture with nothing moving measures zero |
| Live stream from a stand-in RTSP camera | Alert 13 seconds after start; "no picture" 60 seconds after it stopped; "back" 12 seconds after it returned |
| Helmets and vests, on 252 photographs the checker had not been trained on (people at work and elsewhere; photographs, not CCTV) | Bare heads flagged: 91%, and 84% with people shrunk to a sixth of the picture's height. Helmet wearers wrongly flagged: 2%. Missing vests flagged: 87% (74% shrunk). Vest wearers wrongly flagged: 4% or less |
| Browser screen | Every step above done in a real browser |
| Windows (GitHub's Windows Server, not Windows 10) | Setup with `Start.bat`, a second start, start at sign-in and the automatic tests all worked |

**Not tested:** the movement alert on real days of one shed, or on a flock that was
unwell (no such footage is at hand: it has run on made-up pictures over made-up days);
your cameras; helmets and vests on real CCTV; night-vision footage; building-site footage; a dust net,
feed level or a machine that stopped; real Telegram or email accounts; a camera on a
Windows computer.

The poultry set starts its night rule on the stricter setting because of the second
line. "Someone must come here" is always judged more strictly than an alarm.

## What it cannot do

- Find dead or sick birds, judge their health, or weigh them. A test of "something
  has not moved" flagged feeders and walls, so it was taken out. The movement alert
  only says that the flock as a whole is quieter than usual.
- Recognise shoplifting or the act of stealing. It can only say someone is where or
  when nobody should be.
- Know who a person is, or check gloves, boots, goggles or harnesses.
- Measure building progress from a camera, or read dust sensors.

## Privacy and safety

- Put up a notice where cameras record people, and keep pictures no longer than you
  need: India's data protection law covers them. Alerts and pictures are deleted
  after 30 days unless you change that.
- Camera addresses, the Telegram key and the email app password are kept in plain
  files in the data folder. You can set a password for the screen (**Password, backup
  and privacy** on the home page). It does not lock the files themselves.
- **Download a backup** on the same page puts projects, cameras, settings and alert
  history in one file. To restore, close the program, unzip it into the data folder
  and start again. It holds your passwords, so keep it safe.
- With phone alerts on, the alert text and picture go through Telegram or your mail
  service.
- [NOTICE.md](NOTICE.md) lists the licences of the parts it uses.

## Paperwork checks

- **Contracts:** shows the money and time terms in a tender or agreement, each with its page and words.
- **Bill and progress:** the contractor's bill against the contract, the BOQ, site
  measurements and inspection checks. Works out what can be certified.
- **Quality:** test results against limits, and a defect register.
- **Procurement:** purchase orders, deliveries and supplier invoices. Works out what
  can be paid and what material is not accounted for.
- **Monitoring:** progress against the plan.

1. To see it work, press **Load the made-up demo project**, then **Run the checks**.
2. To find the terms in a contract, or to check a contractor's bill, your purchases and
   invoices, or cube and steel test results, from your own files, make a **New project**
   and press the matching link (each is below).
3. For everything else (defects, other tests, inspections, plan), download the **blank workbook**,
   fill in the sheets you need, upload it with the photos (a `.zip` is fine) and press
   **Run the checks**.

## Find the key terms in a contract

Add the tender or agreement, its schedules and the general conditions, as PDF or Word,
then press **Find the key terms**. It looks for:

- performance guarantee, security deposit (retention) and its limit
- mobilisation advance and how it is taken back
- delay damages and their limit, time allowed, deviation limit, price escalation
- defects liability period, and the time for interim and final bills

It also lists where disputes, extension of time, insurance, safety and other clauses
are mentioned. Each figure comes with the page and the words around it. When the
documents give different figures, all are shown. Nothing is used until you tick it and
press **Use in the bill check**. There is an Excel sheet and a page to print.

**It matches wording. It does not read a contract the way a lawyer does, and it can be
wrong.** It can take a figure from the next clause, a worked example or a struck-out
clause, and miss a term worded a new way. Check every figure against its words. Scans
are not read. Word files have page numbers only roughly, if at all. It is made for
Indian works tenders and agreements.

### What this was tested on

| Test | Result |
| --- | --- |
| 4 public documents used while building it (two institute tenders, CPWD General Conditions 2023, a blank World Bank template) | Corrected on these, so not a fair test |
| First version, on 4 documents it had not seen (two tenders, a highway agreement, a bank's conditions) | A wrong figure in each of the four, and several terms missed. Corrected |
| Next version, on 2 more it had not seen (a municipal tender and a bank's tender) | Of 19 terms to be found: 12 right, 2 right with a wrong figure beside them, 3 wrong, 2 missed. Corrected |
| The version you have | Not yet tried on a document it has not seen |

Expect some misses and wrong figures on your contracts. Reading took 3 to 11 seconds
for 40 to 220 pages.

## Check a contractor's bill

1. **The BOQ, with rates.** Upload the spreadsheet you have (`.xlsx`, `.xls` or CSV).
   Titles, section headings, sub-items, several sheets and the government e-tender
   template are read as they are. You are shown what was read, compared with the
   file's own totals, before it is used. If a layout is not recognised, you can point
   out the heading row and the columns.
2. **The contractor's bill.** Lines are matched to BOQ items by item number where the
   bill uses the BOQ's numbers, otherwise by description, rate, quantity and unit.
   A line that could be two items is left for you to choose.
3. **Site measurements.** Download the measurement sheet (your BOQ items), have your
   engineer fill in the total done to date, and upload it. Unmeasured work is
   certified as nothing.
4. **Terms.** Bill date, percentage above or below (percentage-rate contracts),
   retention, GST, TDS, cess, advance, quantity allowed above BOQ, completion date and
   delay damages. Some can be filled from the contract (above).
5. **Check.** You get the figures, a report, and a payment certificate in Excel whose
   sums are formulas. After approval, **Close this bill**: what was certified becomes
   "certified before", so the same work is not paid twice.

BOQs and bills as PDFs or scans are not read. Ask for the spreadsheet they were made from.

### What this was tested on

| Test | Result |
| --- | --- |
| 31 works tenders from IIT Kanpur and IIT (BHU), taken at random and not looked at beforehand (all the government e-tender template) | All read; in every one the items add up to the total written in the file |
| 4 other priced BOQs from two other organisations | All read. The first version read 1 of them; the reader was corrected on these, so they are not a blind test |
| 9 unpriced tender BOQ files from a school (used while building) | All read, and flagged as having no rates |
| Contractor bills **built for the test** from 3 of those BOQs, in 3 layouts (the matching was corrected on these) | Where the bill kept the BOQ's numbers, every line matched. With its own numbering, 212 of 215 matched and 3 identical-looking lines were left to choose; none matched wrongly |
| One full bill through the screen | Net payable equal to a separate calculation, and to LibreOffice's from the certificate's formulas. The same bill sent in again certified nothing |

Not tested: a real contractor's running bill (none is published), and a priced BOQ
drawn up by a private firm.

## Check purchases and invoices

1. **Purchase orders**, then **delivery notes (GRN)**: any spreadsheet with the order
   or note number, item, quantity and, for orders, rate.
2. **Supplier invoices**: your purchase register exported to Excel, for example from
   your accounting program. Turn on stock item details so that quantities and rates can
   be matched; without them the invoices are still checked by themselves.
3. Items are often worded differently on the order, the delivery note and the invoice.
   The same words in another order are matched; anything less certain is put to you to
   pick, and different sizes or grades are never taken for one another by themselves.
4. **Check**: what is billed, held and payable against orders and deliveries, and a
   list to resolve in Excel.

It points out: rate above the order, billed but not delivered, rejected goods, a line
or an invoice entered twice (`AC/007` and `ac-7` are the same number), GSTIN numbers
that are mistyped, CGST and SGST that differ, the wrong kind of GST for the supplier's
state, invoices dated before their order, late and missing deliveries.

A correct GSTIN check digit does not show the number is registered, and cannot catch
every typo. It does not compare with GSTR-2B.

### What this was tested on

| Test | Result |
| --- | --- |
| GSTIN check digit, against the `python-stdnum` library on 40,000 made-up numbers | Agreed on every one |
| 20,000 real purchase lines ([State of California](https://data.ca.gov/dataset/purchase-order-data), 2012-2015), read as an order register | All 19,981 lines that have a quantity and price were read |
| 5,000 of those lines as orders, deliveries and invoices | Each step took under 4 seconds on a 4-core computer |
| Registers **made for the test**, one laid out like a Tally columnar export, with planted faults | Every fault reported |

Not tested: a real export from your accounting program, and your own orders.

## Check cube and steel test results

Upload your **cube test register** and your **reinforcement test results** as you keep
them: one row per cube or per sample, strengths or loads in kN, headings on up to three
rows (7 and 28 days side by side is fine), or a laboratory's form with the casting date
and grade above the table. What was read is shown to you before it is used.

Concrete, by IS 456:2000 as amended (clauses 15.2.2, 15.4, 16.1, Tables 8 and 11; the
amended wording is the one reproduced in CPWD Specifications 2019):

- a sample is invalid if a cube is more than 15% from the average;
- each result must reach fck - 3, and every four results in a row must average at least
  fck + 3 or fck + 0.825 x standard deviation, whichever is more;
- with less than 30 m3 and fewer than four samples, the average must reach fck + 4;
- the number of samples against the quantity poured, where you write it.

Steel, by IS 1786:2008 with Amendment 1: yield stress, tensile to yield ratio,
elongation, weight per metre, bend and rebend, for Fe415 to Fe600.

It also points out results that cannot be right: tested before casting, a "28-day"
result dated a week after casting, a written average that is not the average, "OK"
beside a failing result, and the same three strengths on different pours.

### What this was tested on

| Test | Result |
| --- | --- |
| The figures, against the pages of IS 456, IS 1786 and CPWD Specifications 2019 | Read from the documents |
| Registers **made for the test** in seven layouts, including a copy of the layout of a municipal laboratory's cube test form, with planted faults | Every fault reported |

Not tested: a real register or laboratory report of yours. A contract can ask for more
than these standards, and later amendments can change the figures: check the edition
your contract names. It cannot tell whether a cube or bar was really tested.

## Filling in the workbook

Fill in only what you have. The "Read me" sheet explains every column.

| To check | Fill in | Can add |
| --- | --- | --- |
| Progress | BOQ, Bill, Measurements | Contract, Checks and SOPs, Plan, Milestones |
| A contractor's bill | the above plus Claim and Contract | Certified before, Deductions |
| Quality | the progress sheets plus Test limits and Tests, or Defects | |
| Invoices | Orders, Deliveries, Invoices | Specifications and Labels; Norms and Stock |

- One row of column headings on each sheet, and its own item number for each priced
  BOQ line.
- Type dates as dates, or as DD/MM/YYYY.
- Spell locations and material names the same way on every sheet.
- A table spread over two sheets is refused rather than half read.

Instead of the workbook, any table can be its own `.xlsx` or `.csv` file named
`boq`, `claim`, `measurements`, `checks`, `certified_previous`, `tests`,
`test_limits`, `defects`, `plan`, `orders`, `deliveries`, `invoices`,
`specifications`, `labels`, `norms` or `stock`, with the terms in `contract.json`,
`bill.json` and `sops.json`. The demo in `samples/demo_project` is laid out this way.

## How the money is worked out

**Contractor's bill.** For each BOQ item, *certified to date* is the smallest of:

1. the quantity claimed,
2. the quantity measured on site that passes its checks,
3. the BOQ quantity plus the allowed variation.

This bill is certified to date less certified earlier, never more than claimed, at
the **BOQ rate**. Then tax is added, and retention, advance recovery, delay damages
(after any extension of time) and other deductions are taken, as the contract
terms say.

A location is **not paid** while a check that holds payment is missing or failed, a
test there has failed, or a defect is open there. An AI reading nobody confirmed
counts for nothing.

**Supplier invoice.** The payable quantity is the smallest of the quantity billed,
the quantity accepted and not already billed, and the quantity ordered (plus any
allowed over-delivery). The rate is the billed rate if it is within the allowed
tolerance of the order rate, else the order rate. Nothing is payable on a line
entered twice, or with no matching order, the wrong supplier or the wrong unit. A
delivery whose label does not match the specification is not payable.

## What else it flags

- **Claim:** wrong arithmetic, rate or unit differing from the BOQ, wrong previous
  quantity, items not in the BOQ, quantities beyond the variation limit.
- **Photos:** missing, reused or near-copied across places, taken far from the site
  or long before the record.
- **Schedule:** behind plan, missed milestones, delay damages exposure.
- **Since the last check:** what moved, and quantities that went down.
- **Material:** more gone than the measured work, the stock count and the allowed
  wastage explain.

## Camera watch without rules

The older command still works on its own: camera faults, and movement outside working
hours, without telling what moved.

```bash
python -m progress_verify watch "rtsp://user:password@192.168.1.20/stream" --name gate --hours 08:00-18:00 --days mon-sat
```

## Command line

```bash
python -m progress_verify PROJECT_FOLDER            # writes PROJECT_FOLDER/out
python -m progress_verify PROJECT_FOLDER --as-of 2026-12-27
python -m progress_verify templates project.xlsx    # the blank workbook
```

## Optional: a model looks at the photos

A local model names the trade it sees and the tool compares that with the BOQ
item. It never changes a quantity or an amount.

```bash
pip install openvino-genai huggingface_hub
hf download OpenVINO/Qwen3-VL-2B-Instruct-int4-ov --local-dir vision_model
python -m progress_verify YOUR_PROJECT --vision-model vision_model
```

Small test (December 2026): 17 frames of work in progress taken from short public
video clips, six trades. The right item was accepted for 16 frames; a wrong item
was flagged in 84 of 85 pairings; about 2 seconds a photo on 4 CPU cores.

It gave a trade name to a receipt and to plain coloured blocks, so it does not
reliably spot a photo that is not construction at all. Finished work, plaster,
tiling, painting and waterproofing were not tested. It reads text written on a
picture, so captions can sway it.

## Paperwork checks: not proven yet, and not done

- **No real contractor's bill, accounting export, cube register or test report** of
  yours has been through it yet. Real BOQs and real purchase lines have (see above).
  Compare its first results with your own working.
- Nothing is measured from photos. Quantities come from the measurement records.
- Apart from contracts, it does not read PDFs, and it reads no scans: it needs
  spreadsheets; laboratory reports on paper are typed in.
- Photo dates and GPS can be edited.
- Not computed: price escalation, new rates for quantity deviations, interest.
  Procurement amounts are before tax.
- One screen password at most, no separate users and no approval steps: whoever can
  use the computer can change the files.

## Tests

```bash
python -m pytest
```

The data in `samples/demo_project` is made up, with faults planted in it.
