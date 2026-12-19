# HelpNear prototype (CT80A0000 Data-Intensive Systems, project part 2)

HelpNear connects people who need everyday help (shopping, a ride, snow work…) with
ID-checked volunteers nearby. This is the working prototype of the design from part 1.

Authors: Darja Smirnova, Anuj Rathee

## How to run

Requirements: Python 3.10+ (nothing else: all databases are SQLite files).

```
pip install -r requirements.txt
python mockdata.py      # creates all 14 databases and fills them with mock data
python app.py           # http://127.0.0.1:5000
```

On Windows you can also double-click `run_windows.bat`.
`python mockdata.py` can be run again at any time to start from clean data. Stop `app.py`
first: Windows does not allow deleting a database file that is still open.

## What is implemented (and where)

| Part 1 design | Prototype | Code |
|---|---|---|
| Central database: accounts, ID checks, organisations, categories, regions | `data/node_central/central.db` | `db.py` (`CENTRAL_TABLES`) |
| Regional databases (requests, offers, assignments, chats, thanks, complaints) | one SQLite file per region, 6 regions (Helsinki, Uusimaa, Varsinais-Suomi, Pirkanmaa, Etelä-Karjala, Pohjois-Pohjanmaa) | `db.py` (`REGION_TABLES`), `config.py` |
| Horizontal fragmentation by region | a request is stored only in its region's database; id starts with the region (`PIR-00042`), the app server routes by it | `service.create_request`, `db.region_of` |
| Vertical fragmentation | identity data in a separate table `identity_checks` | `db.py` |
| Lazy primary-copy replication of regional data | triggers log every change, a background worker copies it to the backup on the **neighbour region's node** after 5 s | `db._trigger_sql`, `replication.replicate_region` |
| Lazy centralized replication of reference data | categories/organisations change only in central and are pushed to every region | `replication.replicate_reference_data` |
| Eager replication of accounts | central primary + central backup written in one two-phase transaction (e.g. blocking a user) | `db.central_write` |
| Failover | "Crash" button: backup is promoted, unreplicated changes are lost (shown), app keeps working; "Recover" copies data back. The replication worker, crash and recovery take turns (one lock), so a change is never both copied and counted as lost | `replication.fail_primary / recover_primary` |
| Concurrency (two volunteers press "I'll help") | one short `BEGIN IMMEDIATE` transaction in the regional DB; second one gets "Already taken"; test button runs two threads at the same moment | `service.accept_request`, `service.concurrency_demo` |
| Access control | address + phone visible only to the owner, the accepted volunteer and the regional operator; only verified volunteers can accept; operators create requests only for people of their own region; blocked users are logged out | `service._access_rights`, `service.accept_request`, `app.login_required` |

### Changes after the part 1 feedback

* **People move between cities.** "Search all Finland": the query is sent to every regional
  database (fan-out) and the results are merged; the page shows which databases answered and how fast.
  Volunteers living near a border work in two regions (`volunteer_regions`).
* **Verification of people asking for help.** Requesters can verify themselves with strong e-ID
  (optional, shown as an "ID" badge); requests made by phone through an organisation operator
  are marked as such.

### User scenarios (from part 1)

1. A person asks for help (or an operator creates the request for an older person who called).
2. A volunteer sees open requests near him/her, presses "I'll help", gets the address, chats,
   and the person says "Thank you" when the help is done.
3. Admin: databases page with replication, failover, concurrency test, blocking users, new categories.

### Mock data

`mockdata.py` (fixed random seed): ~2,000 users (people, volunteers, 12 operators, admin),
4,500 help requests, ~5,000 assignments and chat messages, 900 volunteer offers, 12 categories,
12 organisations.

## Files

```
app.py          Flask web front end (pages / routes)
service.py      application server logic: routing to the right database, scenarios, access rules
db.py           schemas, connections, eager write to central, change-log triggers
replication.py  lazy replication worker, failover and recovery
mockdata.py     creates the databases and the mock data
config.py       regions, municipalities, nodes, file locations, replication delay
templates/      HTML pages (_macros.html: shared form fields, _request_list.html: request cards)
static/         style.css: the look of all pages (from the approved Figma UI guide)
                map.js: district maps on Nearby and Ask for help (Leaflet, OpenStreetMap tiles, no API key)
                filters.js: drop-down filters apply right away
                fonts/: DM Sans (SIL Open Font License), vendor/leaflet/: Leaflet 1.9.4 (BSD)
                img/: photos from the design
data/           the databases (created by mockdata.py)
```

## References

* Flask (BSD-3): https://flask.palletsprojects.com
* SQLite: https://sqlite.org
* Course lecture slides L02, L03, L05 (J. Musto, LUT 2026).
