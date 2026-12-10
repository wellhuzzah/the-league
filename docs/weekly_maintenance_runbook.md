# Weekly maintenance runbook

`weekly_maintenance.py` runs every Tuesday and Thursday at 05:00 Eastern standard time, 06:00 during
daylight saving time (Task Scheduler: *Rockwood Weekly Maintenance*; the trigger is pinned to UTC−5,
10:00Z, and is deliberately left that way). Both runs are the same full run. Tuesday imports the week
that ended Monday night (ESPN finalizes it around 3am Eastern). Thursday picks up the waiver claims
processed Wednesday between 07:00Z and 09:00Z, plus that week's stat corrections, and it imports the
week if Tuesday's run couldn't. The importers upsert, so a step with nothing new just logs `(+0)`.
Each run writes one line per step to `weekly_maintenance.log`; the full output of every dry and
live run is in `maintenance_output/<time>_<step>_<dry|live|run>.txt`. Start there.

A tripped guardrail writes **nothing** for that step. The next run re-checks from scratch,
so a one-off ESPN hiccup usually clears itself. If it doesn't, investigate with the rows below.

## Re-running by hand

From a **PowerShell or cmd window** (not Git Bash, and not Claude Code's `!`, which have no real console):

```
cd C:\projects\rockwood
venv\Scripts\python.exe weekly_maintenance.py                        # normal run
venv\Scripts\python.exe espn_import.py --season 2026 --dry-run       # look without writing
venv\Scripts\python.exe weekly_maintenance.py --accept-diffs scores  # override, see below
venv\Scripts\python.exe nfl_team_import.py --season 2026 --dry-run   # NFL teams, look without writing
```

`--accept-diffs` takes `scores`, `waivers`, `teams` or `standings`.

Only use `--accept-diffs <step>` once you know why the guardrail tripped and that ESPN is right.
It shows the problems and needs `ACCEPT` typed; the override is logged as a `warn` line. It is
refused without a console, so the scheduled task can never use it. An unreadable dry run or an
ESPN error can't be overridden.

## Feed step (`activity_feed_archive.py`)

| Log line | Meaning | Check |
|---|---|---|
| `exit=2 ESPN error` | HTTP error or bad JSON from the activity feed | Cookies in `.env` (ESPN_S2 expires); ESPN outage. Retry later. |
| `exit=3 feed gone DURING the season` | ESPN no longer has this season's feed | Has the commissioner renewed the league early? Older snapshots are safe in `espn_raw\activity_feed`, on D: and on GitHub. |
| `info feed gone after the season` | Normal after rollover | Nothing. Disable the feed step or leave it; it just logs this line. |
| `exit=4 snapshot ok, backup failed` | Snapshot saved; D: copy or GitHub push failed | `espn_raw\activity_feed\<season>\runs.log` names the part. D: missing or full; Git auth (see the scheduled-task notes); `secret scan` = a .env value in a file about to be pushed: find it, don't push. The next run retries the push. |
| `GONE: message …` (in the output) | A message present last time is missing now | ESPN deleted or edited it. The earlier snapshot still has it. |

## Scores step (`espn_import.py`)

| Guardrail | Meaning | Check |
|---|---|---|
| dry run exit / ESPN or import error | ESPN error, cookies, or the importer's own stop (unknown slot, empty team map) | Last lines of the `scores_dry` output. |
| could not read the dry run summary | Importer output changed shape | Was `espn_import.py` edited? The wrapper's parser must match. |
| could not read the dry run warnings | The WARNINGS block isn't the header's count of `  - ` lines | Was `espn_import.py` edited? Can't be overridden. |
| dry run warnings: … | Any importer warning except a tolerated empty slot (below), e.g. a matchup with an unknown team id, a starter sum that differs from ESPN, more than 9 starters | The WARNINGS section of the output; `espn_team_map` for the season. |
| team map N teams, expected M | Team count changed | A team added or removed in ESPN? `espn_team_map` rows. |
| completed weeks not contiguous | A gap in decided weeks | ESPN schedule for that week; a postponed game? |
| fewer completed weeks than stored | ESPN reports a decided week as undecided again | ESPN re-scoring after a correction; wait a day and dry-run again. |
| N new weeks at once | More than 2 weeks since the last import | The task missed runs (check Task Scheduler history). Override if the weeks look right. |
| week marked complete but current period is N | Importing a week still being played | ESPN `status`; don't override during a live week. |
| wkN: M matchups, expected 7 | Regular-season week with the wrong number of games | ESPN schedule; a team missing from the map. |
| wkN: starters (M empty slots explained), expected about 126 | More than 3 starters missing that no empty-slot warning accounts for | ESPN returning partial rosters. Compare with ESPN's site. |
| wkN: rows vs stored median | A new week's roster count is far from normal | Partial ESPN response; roster size change mid-season. |
| wkN (playoffs): matchups | Playoff week outside 1–7 games | Playoff settings changed? |
| stored rows missing from ESPN | ESPN no longer returns players we stored | Player id changes or a partial response. Don't override without comparing with ESPN's site. |
| lineup changed after the fact | Stored starters now benched, or new starters in a scored week | Late ESPN lineup corrections. Verify on ESPN, then override. |
| point changes in older weeks / more than 40 | Stat corrections beyond the latest week | NFL stat corrections can land late; check a couple of players on ESPN, then override. |
| draft: ESPN N picks, stored M | Draft data changed | Keeper or pick edits by the commissioner. |
| post-check: … differ | Database doesn't match the dry run after writing | Look at the `scores_live` output; re-run the dry run to compare. |

**Tolerated, not a trip:** `box wkN team T: K starters (expected 9) — empty lineup slot(s).` with K below 9
and no `starter sum` warning for the same team and week. That is an owner who left a slot empty (benched an
injured player, abandoned a playoff lineup); ESPN's score is exactly what was started. The `ok` line ends with
`| empty lineup slots: wk5 team 6 (8 starters)` for weeks imported this run, or `none new (+N in stored
weeks)` afterwards (the importer re-reads every week each run). A newly imported one also gets a one-line
heads-up post.

## Waivers step (`espn_transactions_import.py`)

| Guardrail | Meaning | Check |
|---|---|---|
| dry run exit / `!!! STOPPED` | ESPN error or the importer's own stop | Last lines of the `waivers_dry` output. |
| could not read the dry run checks | Importer output changed shape (including the `[faab]` header disagreeing with its team lines) | Was the importer edited? |
| could not read faab_adjustments.json / entry N is malformed | Bad JSON or a bad entry in the manual file | Fix the file (format below). Can't be overridden. |
| ESPN returns fewer rows than stored | ESPN dropped transactions from history | Never override without finding which rows; they'd stay in the DB anyway (upserts don't delete). |
| N new rows at once (limit 150) | Unusually many moves since the last run | Missed runs, or a reprocessed season. |
| latest period before stored week | ESPN's season looks earlier than ours | Wrong season, or ESPN status lagging. |
| unresolved player ids | Players ESPN didn't name | New players; re-run later, or check `kona_player_info`. |
| waiver claims disagree with ESPN on dates | Executed claims vs ESPN's waiver process log | A claim reversed by the commissioner? Compare the dates listed in the output. |
| FAAB spent matches ESPN for only N/14 teams after trades (ESPN minus expected: …) | For some team, ESPN's spent budget ≠ its executed waiver bids + FAAB it sent in completed trades | `looks like $X from ESPN team A to ESPN team B` = an equal and opposite pair: a trade with FAAB the archived feed doesn't show (feed step failed, or the trade completed after the snapshot; next week usually clears it). Otherwise commissioner budget edits, or a missing claim. `no archived feed snapshot could be read` = check `espn_raw\activity_feed\<season>`. |
| ESPN team N has no FAAB spent figure | ESPN returned no `acquisitionBudgetSpent` | Partial ESPN response; retry. |
| draft-row truncation check failed | ESPN returned fewer DRAFT rows than `draft_picks` | Partial responses; retry. |
| post-check: rows stored vs dry run | Database doesn't match the dry run | Look at the `waivers_live` output. |

**FAAB in trades.** This league can trade FAAB. ESPN's spent budget includes it (sender up, receiver down)
but the transactions API doesn't. The wrapper reads it from the archived activity feed: a type 290 message
(from = sender, to = receiver, targetId = dollars) in a completed-trade topic (type 244), from every complete
snapshot in `espn_raw\activity_feed\<season>`. It passes only if that explains ESPN's figure exactly, for every
team. The `ok` line lists them (`| FAAB in trades: $10 ESPN team 8 -> 4 (new)`); a new one gets a heads-up post.
`espn_transactions_import.py --dry-run` on its own still prints the raw mismatch (e.g. 12/14); that is expected.

If ESPN shows a FAAB transfer the feed never will (e.g. the feed was lost), confirm it on ESPN, then add it to
`faab_adjustments.json` in the repo root (absent by default; tracked in git):

```
[{"season": 2026, "from_espn_team": 8, "to_espn_team": 4, "amount": 10, "note": "why, and where it was confirmed"}]
```

Don't add a trade the feed already shows; it would be counted twice and fail.

## Teams step (`nfl_team_import.py`)

Runs after the waivers step, in season only. It reads the ESPN responses the scores step just archived
plus nflverse's weekly roster file for the season (downloaded each run, saved under
`espn_raw\nflverse\`), and rewrites that season's `player_team_weeks`, the season's `nfl_teams` and
`players` (each league player's team now). It never calls ESPN.

| Guardrail | Meaning | Check |
|---|---|---|
| dry run exit | Missing archive file (no `kona_player_info` or `proTeamSchedules_wl` for the season), an nflverse team abbreviation it doesn't know, no nflverse copy at all, or a DB error | Last lines of the `teams_dry` output. A new abbreviation (a relocation) goes in `NFLVERSE_TEAM`. |
| could not read the dry run summary / warnings | Importer output changed shape, or the season isn't in it | Was `nfl_team_import.py` edited? |
| N/M league rows without an NFL team (limit 2%) | Far more box score, transaction or draft rows than usual (about 0.5%) have no team | nflverse file empty or stale (`nflverse` in the log line says `saved copy`)? ESPN responses missing stat lines? |
| N of M stored rows would be removed | Rows for past weeks vanishing | A transaction or box score row removed upstream, or a partial nflverse file. Compare the dry run's numbers with the last `ok` line. |
| players: N rows vs M stored | The current-season player pool shrank | A partial `kona_player_info`; retry next week. |
| no players section | The season run isn't the latest one in `draft_picks` | Season rollover in progress. |
| post-check | Database doesn't match the dry run | Look at the `teams_live` output. |

**Warnings are not fatal**, only counted on the `ok` line: nflverse contradicting a week ESPN shows the
player playing (nflverse is then ignored for him that season; it has mixed up same-name players), a
failed nflverse download (the saved copy is used), or an ESPN id nflverse gives to two people.

Rebuild everything (after changing the rules): `venv\Scripts\python.exe nfl_team_import.py --all`
(dry run first with `--dry-run`).

## Standings step (`playoff_status_import.py`)

Runs after the teams step, in season only. One ESPN call (views `mTeam`, `mStandings`, `mSettings`,
archived as usual) gives each team's seed, clinch type and simulated playoff odds, and the playoff
format. It replaces that week's rows in `playoff_status` (`through_week` = games every team has played,
so earlier weeks stay as history) and the season's `playoff_settings`. The Season page's IN / PLAY-IN /
OUT tags and its Playoffs tab read them. Needs the season's `espn_team_map`, which the scores step writes.

| Guardrail | Meaning | Check |
|---|---|---|
| dry run exit | ESPN error, a team missing from `espn_team_map`, teams with different numbers of games played, or a team without a record or seed | Last lines of the `standings_dry` output. Different games played = run mid-week; wait for the week to finish. |
| could not read the dry run summary / warnings | Importer output changed shape, or the season isn't in it | Was `playoff_status_import.py` edited? |
| N teams, expected M | ESPN's team count differs from `espn_team_map` | A team added or removed? |
| seeds are not 1-N | ESPN sent duplicate or missing seeds | A partial response; retry. |
| through week N, but week M is already stored | ESPN's records went backwards | ESPN re-scoring; dry-run again later. |
| regular-season weeks / no longer reseed / playoff teams | The league's playoff settings changed | `REG_SEASON_WEEKS` (13) and the bracket (`app/playoffs.py`, which assumes reseeding) need updating first. |
| post-check | Database doesn't match the dry run | Look at the `standings_live` output. |

**Warnings are not fatal**: a clinch type ESPN hasn't sent before is stored as sent and named in the
output; `app/playoffs.py` (`status_tag`) treats any type other than `UNKNOWN` and `ELIMINATED` as IN.

## Recap step (`scripts/league_recap.py`)

Posts a short recap of each new week to the league's Discord channel: the results (in the playoffs by
round and with seeds, then the consolation games and the toilet bowl, and the champion after the final),
six highlights by the Awards tab's rules, next week's playoff games once they're set, and a link to the
season page. It runs in season, after the standings step, only when `.env` has `LEAGUE_WEBHOOK_URL` and
the scores step didn't fail. It only reads the database.

To set it up: in Discord, *Server Settings → Integrations → Webhooks → New Webhook*, pick the league's
channel, *Copy Webhook URL*, and add `LEAGUE_WEBHOOK_URL=<that URL>` to `.env`. Anyone with the URL can
post to the channel, so keep it as private as a password. To see a recap without posting it, or to post
one now:

```
venv\Scripts\python.exe scripts\league_recap.py                          # the newest week, printed only
venv\Scripts\python.exe scripts\league_recap.py --season 2025 --week 17  # any stored week
venv\Scripts\python.exe scripts\league_recap.py --post                   # post the newest week now
venv\Scripts\python.exe scripts\league_recap.py --auto --dry-run         # what the next run would post
```

`league_recap.state` (gitignored) holds the last week posted. Each run posts every stored week after it,
at most two, so a post that failed goes out on the next run. With no state file yet, a run posts a week
only if it imported that week itself; otherwise it records the newest week without posting it, and the
first recap is the following week (`--post` posts the skipped one). Delete the file to start over. The
recap goes out on Tuesday, so Thursday's stat corrections aren't in it.

| Log line | Meaning | Check |
|---|---|---|
| `skip LEAGUE_WEBHOOK_URL not set` | Not set up | Nothing, unless you want recaps. |
| `ok posted 2026 week 14` | Posted | Nothing. |
| `skip nothing new: …` | Thursday's run, or the week was already posted | Nothing. |
| `skip start at … without posting it …` | The first run after the webhook was added, and it imported no week | Nothing; `--post` posts that week if you want it. |
| `FAIL exit=1: ERROR: posting … failed (HTTP 401/404)` | The webhook was deleted in Discord, or the URL is wrong | Make a new webhook and update `.env`, or delete the line to stop recaps. The next run posts what was missed. |
| `FAIL exit=1: ERROR: posting … failed (HTTP 429, 5xx or ConnectionError)` | Discord rate limit or outage | Nothing; the next run tries again. |
| `FAIL exit=1: ERROR: LEAGUE_WEBHOOK_URL is not a Discord webhook URL …` | The value isn't `https://discord.com/api/webhooks/…` | Fix it in `.env`. |
| `FAIL exit=1: ERROR: … has N of 7 games stored` | A regular-season week is only partly in the database | The scores step's output. |
| `FAIL exit=1: ERROR: can't read league_recap.state …` | The state file is damaged | Fix it, or delete it to start over. |

## Records step (`scripts/records_season.py`)

Closes out the season. `records` has one row per team per finished season (regular-season record and
points, final standing, champion, sacko), and those rows are what mark a season finished across the site.
The step does nothing until the season's playoff games are in `matchups`. From then on it runs the script,
which stops (`skip`) until ESPN has final ranks for every team and the final is stored. Once the season is
finished and has no rows:

- a **Tuesday** run logs `ready to insert 14 rows; champion …, sacko … | the rows go in on Thursday's run`
  and posts that line as a heads-up;
- the **Thursday** run inserts them (`--apply`), as long as its scores step didn't fail, so the final's stat
  corrections are in. It logs and posts `inserted 14 rows; champion …, sacko … | undo, as postgres:
  scripts\rollback_records_<season>.sql`, and leaves `scripts\records_<season>.sql` (the record of what
  went in) next to that rollback. Commit both.

`--apply` runs as `rockwood_writer`, which may INSERT into `records` but not UPDATE or DELETE it
(`schema_v3.sql` section 14): the run can add a season once and can never change a stored row. After
that, each in-season run checks the stored rows against the games and ESPN.

| Log line | Meaning | Check |
|---|---|---|
| `skip … playoffs not in matchups yet` / `skip … isn't finished: …` | Normal until the final | Nothing. |
| `FAIL … still has no final standings: …` | ESPN still has no final ranks after January 31 | ESPN's standings; `venv\Scripts\python.exe scripts\records_season.py --season <season>` says what's missing. |
| `FAIL … stored rows differ (…) \| fix by hand: …` | The stored rows no longer agree with the games or ESPN (a late stat correction, a commissioner edit) | The script, run as shown, lists them. If ESPN is right, `--sql` writes the fix; apply it by hand as postgres. |
| `FAIL exit=1: ERROR: …` | Something the script won't decide: ranks that aren't 1–14, records that disagree with ESPN, a tie for most points | Its message. A tie for most points is decided by hand: `--sql`, edit, apply. |
| `FAIL exit=1: … permission denied for table records` | `rockwood_writer` can't INSERT into `records` | Apply `scripts\records_writer_insert.sql` as postgres (rehearse, then `-v commit=1`), or insert by hand with `--sql`. |
| `FAIL exit=1: … already exists …` | `scripts\records_<season>.sql` is left from a `--sql` run by hand | Apply it, or move it aside for the next Thursday run. |

To insert by hand instead (or before Thursday): `venv\Scripts\python.exe scripts\records_season.py --season
<season> --sql`, then rehearse and apply the file as its header says. To undo an insert, run
`scripts\rollback_records_<season>.sql` as postgres the same way.

## Backup step (`nightly_backup.py --push`)

Runs every time, in or out of season, after the imports: a fresh dump, then a redacted plain-SQL copy
committed to `rockwood-archive` as `db/rockwood.sql`, plus a mirror of `docs\` as `docs/` (committed only
when something changed). The nightly task (*Rockwood Nightly Backup*, 03:30) does the same without the
push, and also copies `docs\` to `D:\Backup\rockwood\docs`. Details: `logs\nightly_backup.log`.

| Log line | Meaning | Check |
|---|---|---|
| `exit=1` / `dump FAIL` | pg_dump failed, or the dump lacked a required table | `BACKUP_DATABASE_URL` in `.env`; Postgres running; D: present and not full. Earlier dumps are untouched. |
| `exit=2` / `espn_raw FAIL` | robocopy returned 8+ | D: missing or full. |
| `exit=8` / `push FAIL` | Git or the secret scan failed | Git auth as for the feed step. `secret scan: dump contains the value of X` = a `.env` value is in the database: find the row, don't push. `secret scan: docs\… contains …` = a `.env` value in a docs file: remove it. `paths are ignored` = something new written to `rockwood-archive` that its allowlist `.gitignore` doesn't list. The next run retries. |
| `exit=16` / `docs FAIL` | robocopy of `docs\` to D: returned 8+ | D: missing or full. |

## Analyze step

`SELECT rockwood_analyze()` refreshes planner statistics. `rockwood_writer` can't ANALYZE tables it
doesn't own on PG 16, so the function (owned by `postgres`, SECURITY DEFINER) does it, and only
`rockwood_writer` may call it. `analyze FAIL … permission denied for function` = the grant was lost;
`function rockwood_analyze() does not exist` = it was dropped. See `docs/rockwood_reference.md`.

## Notifications

`NOTIFY_WEBHOOK_URL` gets a message when a step fails or when no run has fully succeeded in 8 days, and a
one-line heads-up when a clean run lets through a newly imported empty slot or a new trade's FAAB, finds
the season over, or inserts its records rows.
`HEALTHCHECK_URL` is pinged every run (`/fail` on failure), so its own schedule alerts you if the
task stops running altogether. Its schedule should expect both runs (a Tuesday and Thursday cron), or
the Thursday pings alone keep it green. The 8-day stale alert only fires when both runs have stopped
or failed. Messages contain the run's log lines with every `.env` value redacted.
`LEAGUE_WEBHOOK_URL` is only for the recap step's posts to the league's channel; alerts never go there.

## Tests

`venv\Scripts\python.exe -B -m unittest discover -s tests -v` runs every suite; `test_bracket.py` checks the
playoff bracket against 2025's real games, offline. `test_league_recap.py` checks the recap's text and which weeks a run posts (offline, plus two read-only
database tests). `test_guardrails.py` replays
captured dry runs through the guardrails offline (no DB, ESPN or notifications). `test_api_smoke.py` needs
the database: it starts the API from the working tree on a spare port as `rockwood_api` and calls every GET
route (read-only; skipped if `.env` has no `API_DATABASE_URL`). Run them after any change to `weekly_maintenance.py`, then
`venv\Scripts\python.exe -c "import weekly_maintenance, ddns_update"`, since the DDNS task imports the wrapper.
