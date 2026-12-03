# ff — the fantasy system. Runbook.

Built 2026-09-16 after a week in which the same question got different answers, a
rostered player was recommended as a waiver add, an IR player was recommended twice,
a handcuff was flagged as a drop, a defense was told to be swapped in when it was
already starting, and the projection board's top two names had played three snaps
between them. Every one of those is now a regression test, and nothing ships unless
all of them pass.

Code lives at `/home/claude/bsb2` in the session and is mirrored to the project under
`claude/system/`. **The container is ephemeral; the project copy is the one that survives.**

---

## Shipping the engine to the runner (11-10: Caleb: "build a way to upload these changes to github yourself")

The runner only ever sees `engine.tar.gz` at the repo root. Since 11-10 the thread ships it
through Caleb's own Chrome (he is signed in to GitHub there; no token is ever handled):

1. Build the SLIM archive (under the 10 MB upload cap — the Kalshi archive and old state
   snapshots are rebuilt on the runner from the repo's own data/archive and runner dir):
   `cd /home/claude/bsb2 && { ls -t data/state/BSB/*.json | tail -n +3; ls -t data/state/HH/*.json | tail -n +3; } | sed 's#^#./#' > /tmp/state_excl.txt && tar -czf /mnt/user-data/outputs/engine.tar.gz --exclude='__pycache__' --exclude='.git' --exclude='*.pkl' --exclude='./data/kalshi_pages' --exclude='./data/kalshi_archive' --exclude='./data/out_*.txt' --exclude='*_new.csv' --exclude='./lineup-card.html' --anchored --exclude-from=/tmp/state_excl.txt .`
   (`--anchored` LAST: an unanchored snapshot name also matches the scenario fixtures'
   snapshots and the harness dies on an empty state dir — the 11-10 03:59Z refusal.)
   Then unpack it somewhere else and run `FF_FAST=1 python3 ff.py check` through a
   /home/claude/bsb2 symlink swap before uploading.
2. Claude in Chrome: open https://github.com/calebgarrett/ffdata/upload/main, `find` the
   "Choose your files" input, `file_upload` the archive from /mnt/user-data/outputs, type a
   commit title, click Commit changes (screenshot first — a ProTip line shifts the button).
3. Open https://github.com/calebgarrett/ffdata/actions/workflows/pull.yml → Run workflow →
   Run workflow (main). ~2.5 min. Then `git -C /home/claude/ffdata_repo pull` and read
   docs/run.txt / docs/card_stamp.txt for the new engine's stamp.

Fallback when Chrome is not up: send the archive with SendUserFile and Caleb uploads it.

## The one command

```
python3 ff.py run
```

That is the weekly routine. It does, in order, and refuses to continue if any step fails:

1. **check** — the gate regression (17 cases) and the system regression (27 cases).
2. **week** — both lineups by exact assignment, diffed against the slots that are actually filled.
3. **wire** — both free-agent pools by subtraction, audited, ranked usage-first, gated.
4. **season** — December environment (weeks 15–17) and byes, from posted look-ahead lines.
5. **card** — regenerates the Lineup Card **from that output**. Nothing on the card is typed by hand.

Other commands:

| command | what it answers |
|---|---|
| `ff.py status` | "Are we good?" — state age, next locks, open ledger items, starters nobody projects |
| `ff.py check` | the two regression suites, with detail |
| `ff.py week` / `wire` / `season` / `card` | one step of `run` |
| `ff.py decline BSB add "Player Name"` | record a "no" so the call is never re-raised without new evidence |
| `ff.py outcomes` | resolve and score every decision whose week is complete (idempotent; also runs at the start of every build) |
| `ff.py bid "Player Name" 7` | record Caleb's own BSB bid — a losing bid never reaches the pump |
| `ff.py scenarios` | the scenario suite (frozen fixtures + mutations, diffed against expected plans); also part of `check` |
| `ff.py plan-json` | build and print data/plan.json, the normalized plan |
| `ff.py edge` | the Tuesday EDGE REPORT: lineup edge vs a Yahoo autopilot, calls by kind, adds and breakout precision, calibration, rivals |

---

## The five things that make it reliable

**One clock.** `lib/clock.py`. Everything is US Eastern. The NFL week, the BSB waiver
deadline (Wednesday 06:00 ET), every kickoff, and a *lineup phase* per game — `early`,
`decide` (≤36h), `alert` (≤24h), `locked`. Caleb's rule, "don't worry about lineup
changes unless it's at least 1 day before the game," is enforced by the phase, not by memory.

**One state.** `lib/state.py`. A snapshot of every roster in each league, with slots, with
a pull time. Yahoo's repeated slot names (RB, RB, WR, WR, WR) are numbered so a lineup
dict can never silently drop a starter. The state knows its age and refuses purposes it is
too old for: 18h for a lineup call, 30h for an add/drop. **Every recommendation is a diff
against this object.** A start call on a player already starting is filed `already_set`
and never surfaced.

**One ledger.** `lib/ledger.py`. Every call, with a status — `proposed`, `executed`,
`already_set`, `declined`, `superseded`, `expired`. Each run begins by reconciling open
items against live state. A new call that contradicts a prior one is marked as a
reversal and the prior is superseded by name. A declined call BLOCKS in the gate until
there is new evidence.

**One projection layer, one scorer.** `lib/project.py` builds one stat line per player,
market-first — Kalshi ladders (price = probability; a ladder is a distribution), then
Vegas implied totals, then DraftKings props (line only, median→mean corrected), then
Sleeper. `lib/score.py` scores that same line under either league's rules. LaPorta's
4.24 receptions is one number from one source that becomes 4.24 points in BSB and 3.82
in HH. Two leagues cannot disagree for modelling reasons. A player nobody covers is
**unknown, never 0.00**. Market readiness is per game: on a Tuesday only Thursday is
priced, and everything else says PROVISIONAL.

**One gate.** `lib/gate.py`, twelve checks, each encoding a real failure:

| gate | what it caught |
|---|---|
| G1 ownership | Kenneth/Kenny Gainwell recommended as a free agent; he was on Rick's bench |
| G2 designation | Jordyn Tyson recommended twice; he is on IR |
| G3 role | Ray Davis flagged as a drop; he is the James Cook handcuff |
| G4 horizon | "Drop the 49ers" off a season number; DEF is a weekly matchup slot |
| G5 sources | Yahoo and Sleeper called two sources; both are Rotowire |
| G6 magnitude | Yahoo's roster "points" column read as points; it is a rank |
| G7 readiness | a Sunday start/sit answered on Tuesday with no market posted |
| G8 freshness | replacement level from a stale pull |
| G9 reversal | six silent reversals in one session |
| G10 mechanics | a start-then-drop planned inside one scoring week |
| G11 role registry | Germie Bernard (3 snaps) and Ty Johnson (RB3, hurt) topped the projection board |
| G12 state | "swap in the 49ers" when they were already in the slot |

**One input contract** (`lib/contract.py`, 10-04). Before anything is decided, `ff.build()`
runs `contract.check(root, now, week)`: seventeen invariants (C1–C17), each the failure that
taught it — one week per run, every timestamp parsed by `lib/ts.parse_ts` (ET, zone required
unless the source is declared naive), per-purpose freshness, roster shape, frozen team pages
the log cannot correct, defenses keyed by team, the tag vocabulary, in-game Kalshi ladders,
kickoffs checked against Yahoo, props from another week, Kalshi completeness, the transactions
log's age, the matchup page's arithmetic, file columns, the registry and ledger parsing, and a
single writer. **REFUSE** stops the run (`data/out_contract.txt` says why; the previous card
stands) — or, scoped to one input, drops that input (C10 props). **DEGRADE** runs with flags:
lineup calls PROVISIONAL, adds/drops BLOCKed in G8 (which now reads real input ages from the
manifest, not the caller's date), withdrawn markets not inferred, Yahoo's kickoff used. **WARN**
is printed and listed on the card's Inputs panel. As-of is read from content (pulled_at
columns, `data/yahoo/pulled.txt`, archive stamps, `data/asof.json` written by the loader) —
never a file's mtime. The loader runs the same checks on each pump file and does not install
one that fails, naming the code. The designation vocabulary, the lock predicate and the BSB
waiver run (the log's actual time, else Wed 06:00) live once, in `lib/rules.py`. A registry
`add_yes` entry older than 14 days is demoted (C16 WARN): week-1 usage is not week-4 evidence.

---

## The role registry — the tiebreaker

`data/roles.json`, mirrored to `claude/verified-roles-2026-wk2.md`. Sourced beat reporting
and published snap counts, dated. Four lists: `hold`, `drop_ok`, `add_yes` (with a
`priority` that encodes the reasoning, e.g. Hutchinson above Antonio Williams because
Higgins' ACL makes the role permanent), `add_no`, `unavailable`.

**A projection forecasts production. A snap count observes whether a player is on the
field. Where they disagree, the snap count wins.** No player is added without a usage
row. Realized usage is its own evidence family in the gate, separate from any projection,
even when Rotowire published it.

Re-verify entries older than seven days. The weekly usage pull (snap %, route %, target
share for the top ~40 available at each position) is the one input that still comes
from a research subagent rather than a fixed endpoint.

---

## Doctrine the code enforces (all Caleb's, all stated in the thread)

**The objective (Caleb, 10-13): every policy decision is about maximizing his chance to
win the league.** Nothing else — not "value", not tidiness, not saving money. A rule that
cannot be traced to P(win) is wrong.

- FAB (BSB), 10-13: unspent FAB is worth nothing in January, so a dollar's price falls as
  the runs left shrink. A FIRM claim (a hole cover, next-man-up) bids to WIN it — the
  league's 75th-percentile winning bid (`rules.fab_bid_firm`) — from the money above the
  reserve. The reserve (`rules.fab_reserve`: $60 through week 10, $30 through 12, $0 after)
  is held for a Tier-A player and only a Tier-A claim dips into it. Non-firm Tier-B
  streams take the floor. Dollars above the reserve cost J 0.01 each (a tie-break);
  dollars that eat into it cost 0.1 each. Tests: test_plan 8b.
- Free agents (10-13): a player no source projects this week, or in his team's last played
  weeks on disk, is O — not clear — and worth 0; never an add (Achane, torn ACL, was
  proposed as a $1 claim off a preseason number). `facts._wire_pulse`, test_plan 5c.

- **The drop is the planner's spot, never a hand pick** (10-24). When Caleb asks for a move
  by hand ("I want Mayfield now"), the drop is the spot the planner ranks for that add —
  `data/plan.json` names it — not whichever bench player comes to mind. The hand-picked
  49ers (a spare DEF with stream value) over Hutchinson (2.3 pts, Houston's WR4; the
  planner's drop spot for every add that week) was wrong, and Caleb caught it: "I think
  the 49ers are more valuable than all the junk WR on the bench." Spots rank by what the
  roster loses — a spare DEF/K is worth its stream optionality (~1/wk), a bench skill
  player his rest-of-season value — and the planner already does that arithmetic.
  Tests: test_plan 8h (the spot is the weakest bench skill player, never the spare DEF).
- **An IDP can be dropped, and a DEF/K hole fills from a replacement-level body** (10-28).
  The Texans' bye left HH's DEF slot empty and the planner said 'no roster spot exists':
  every IDP drop failed G3 (no defensive snap feed, so no role is ever 'checked') and G5
  (one source, forever), and 'a DEF never costs a skill player or an IDP' barred the rest.
  Now: an IDP drop takes G3/G5 as WARNs (a relative-value call among players who all
  carry the same single source); a HOLE at DEF/K may take a bench player at or below
  `HOLE_VOR_MAX` (1.0/wk) over the free replacement at his position — the 5th DB, never
  the real WR; streams keep the old rule. A DEF/K on bye is a legal weekly drop (the blend
  is its second family and its per-week number). The legacy bye-cover path never takes
  a skill/IDP drop (scenarios s04/s05). Tests: test_plan 8a3, test_system (bye DEF drop).
- **A DEF/K stream may cost a dead bench body, never a real player** (10-28, Caleb: dropped
  Pierre Strong — Green Bay's third RB at 0.75/wk — for the week-8 Commanders and kept the
  49ers for their week-9 matchup; the engine had named the 49ers because 'a stream never
  costs a skill player' made the dead RB spot illegal). The rule is about REAL players:
  a bench player at or below `HOLE_VOR_MAX` (1.0/wk) over the free replacement at his
  position is a legal spot for a stream as for a hole. Caleb's other reason — the 49ers
  traded for DeForest Buckner and are loading up on defense — is read through the market:
  if it matters, San Francisco's opponents' implied totals fall and the December table
  moves on its own; the registry never pre-empts the lines. Tests: test_plan 8a4.
- **A bye-week hole is filled, and never by cutting the bye man** (11-05, Caleb: "why am I
  starting Watt" — PIT on bye, the HH DL slot empty, the card said 'lineup optimal' because
  no bench DL existed and every free DL failed G5). Three rules: a HOLE cover passes G5 as
  a WARN (the slot is a verified zero, the gate's own exception, `floor_is_zero`); a hole
  cover may take the spare DEF (fungible); the bye man is not the spot for his own
  one-week hole unless the cover beats him by `HOLE_BYE_UPGRADE` (3/wk) rest-of-season.
  Tests: test_plan 8a5.
- **The best DEF in the league is never the stream's spot; played games outrank the
  preseason** (11-10, Caleb: "dropping the vikings is crazy ... that's the best def in the
  league"). V144 named the Vikings as the drop for a week-10 Ravens stream. Three failures,
  each now a rule. (1) Every rest-of-season number was the PRESEASON blend ÷ 17 — the
  Vikings 7.2/wk, a free Eagles unit 7.5; on the field the Vikings were first in the league
  at 11.1 a game in BSB scoring and the Eagles 2.9. `lib/ytd.py` scores the pump's realized
  stat lines (data/usage_wk{t}_{POS}.csv, now K and DEF and every week) with the outcome
  ledger's scorer and `facts._ros` blends them with the preseason by games played
  (`YTD_K`: 3 games of prior for DEF/K, 6 for skill players). (2) The stream phantom — the
  free unit credited to a cut DEF/K's slot in later weeks — could be worth MORE than the
  cut man, so cutting the best DEF read as a gain; it now restores the slot to at most his
  own value. (3) With three units the planner was indifferent between them and cut the
  first key alphabetically; now the spare is the weakest by rest-of-season value, a
  non-spare DEF/K is a one-for-one only for a unit `DK_SWAP_MARGIN` (1/wk) better, ties in
  the assignment fall on the cheaper man, and a THIRD unit makes the spare a dead spot any
  add may take (Estime for the Commanders, the RB1 out two weeks). A Tier B's 'depth'
  source that is itself one week of usage is not a second source. A Tier B on Sleeper's
  trending adds bids the ladder's top decile, not the band-B dollar (Estime at $1 would
  never process). The Vikings are a registry hold. Tests: test_plan 14, 14b, 14c.
- **A planner that crashed has decided nothing, and a refused card is a failed run** (11-24).
  An add_yes entry written without `usage_wk1` raised KeyError in the registry gate; both
  leagues' planners died and the card went out reading "Nothing needs a decision". Now the
  gate reads registry fields with fallbacks, a planner failure refuses the card, and
  `ff.py run` exits 3 on a refused card so the Action never stamps the last card as this
  pull's. Tests: test_plan 22.
- **Three players, one name: the projected row with a team is the player** (11-22). Sleeper
  lists three Josh Johnsons — Arizona's starting QB with a line, and a teamless RB and WR
  with none. The last row read won the key, the QB's Kalshi passing ladder landed on a
  'WR', and the 7 am card said "add Josh Johnson, drop DeMario Douglas, start him at WR1".
  `project.row_rank` now keeps the row with a projection, then the row with a team.
  Tests: test_plan 21.
- **A nickname that shares nothing with the name is still the same man** (11-21, Caleb:
  "Connor is not available" — which sent me back to the Cardinals backfield). Yahoo rosters
  him and Kalshi prices him as 'Bam Knight'; every projection feed calls him Zonovan
  Knight. Two failures from one missing alias: his five market ladders matched nobody (he
  read as one source), and Regulators' starting RB sat in the free-agent pool as the
  week's best free back — I told Caleb so. Now `names.EXPLICIT` carries the alias; the
  phantom audit treats a pool player and a roster player with the same surname, team and
  position as one man when the roster's name matches no projection row at all; and the
  status block prints any player Kalshi prices on two or more series that no projection
  row matches (`Projections.kal_unmatched`). Also: a Tier-B add may take the spot of a
  same-position body who is below the free replacement and below the add himself, and
  like-for-like depth is charged net of the man who takes the spot. Tests: test_plan 20.
- **P(beat opponent) is against the lineup he will FIELD, not the page as set** (11-21,
  Caleb: "anything else I can do to get the win in BSB this week? i really want that one").
  The card had read 80-86% all week against Short Bus. Their page still held Bijan Robinson,
  Rashid Shaheed and Brandon McManus, all on bye: 83 points as set, 107 with the bench in,
  116 with a free kicker — and the honest number was 37%. `winprob.evaluate` now re-solves
  every other roster's unlocked slots for its best legal lineup (started players keep their
  slot), streams the best free K/DEF into a slot the roster cannot fill (`fill`), keeps the
  as-set figure as `p_opp_as_set`, and prints both when they differ by 3+ points. The
  league median is computed on the same fielded lineups. Tests: test_plan 19.
- **A flat ladder is not a price** (11-21). Jalon Daniels, Tampa Bay's backup QB: four
  tradable rushing-yard rungs from 15+ to 30+, all quoted near 0.47. A flat line fits any
  fat tail with zero error and the mean came back 193 yards — a 30.7-point quarterback on
  top of the free-agent board. `market.fit_yards` now refuses a ladder whose rungs do not
  slope (`LADDER_MIN_SLOPE` 0.15) or whose fitted mean sits beyond `LADDER_MAX_REACH` (2.5x)
  the highest strike; `FITS_VER` 4. Tests: test_plan 18.
- **QB for QB: the hurt QB2 is the spot for the QB who replaces him** (11-18, Caleb:
  "douglas has been a really good wr, are we sure he is the drop?"). Herbert, the cover for
  the Stafford bye with Mayfield (foot) not expected to play, named DeMario Douglas — 15+
  in four of his last six on a rising snap share. Mayfield was not a spot: the drop gate
  blocked him on thin data (G3/G5, no Sleeper line), and the depth term charged a dropped
  bench QB in full while crediting nothing for the better QB who took his place. Now, in a
  one-QB league carrying two, the lower QB is the 'spare' — a QB-for-QB swap spot that
  G3/G5 do not protect, that no non-QB add may take, and whose depth is charged NET of the
  QB replacing him; and a third QB never costs a skill player while that spot exists.
  Tests: test_plan 17.
- **A feed that has gone silent twice is no pulse, this week included** (11-18). Michael
  Wilson (ARI WR, neck fracture 11-08, out for the season) was projected in week 9 and
  blank in weeks 10 and 11; the pulse judged only PAST weeks, read 'projected in week 9',
  and the morning the 7-day rival-drop window lapsed the depth producer priced a $1 claim
  on his realized 13.8 a game (dropping Estime). Now the current week counts as a played
  week when his team has a game and the week's file is on disk — blank now and blank last
  week is dead; one blank week is still a tag's job (Mayfield, foot, uncertain). Stash
  verdict keys are canonicalised so a verdict typed 'michael wilson' hits the blend's
  'mike wilson'. Tests: test_plan 5c2.
- **A rival's drop of a real role is a fact the feeds may not carry yet** (10-25). McLaurin
  (season 204) tore up a knee on Monday night, out for the year; Washington's bye hid it
  from the free-agent pulse (he was projected in his last played game) and the planner
  priced a $1 claim the morning after WINdianapolis dropped him. Now `Fact.rival_drop`
  carries the latest drop of a player by another manager within 7 days, and the planner
  blocks any 100+ point role so dropped (G15) until a registry add_yes says a person
  looked. A rival who held a WR1 for six weeks and cut him after one game knows something.
  Tests: test_plan 5e.
- **A one-QB roster carries a backup when the spot is dead** (Caleb, 10-24: "given how
  important QB is, is it not worth keeping a backup?"). The point terms never ship a
  backup who never starts, so the objective carries an explicit insurance term
  (`Objective.insurance`, `INS_P_MISS` 0.06/wk x (backup − free replacement), the free
  replacement discounted by half from week 13, when every contender has stashed the spare
  QBs). It applies only when the league starts one QB and the roster holds one; it is
  ~2.5 J for a 17/wk backup, about the week-11 bye cover's worth, so the pair ships into a
  dead bench spot and never into a real player. Superflex (HH) is not a one-QB league
  (G14 covers QB depth there). Tests: test_plan 8h.
- **A cut DEF/K is replaced, not emptied** (10-23). In every week after W the objective
  values a cut defense or kicker at the best free one (`_stream_value`), because that is
  what the stream call will do; the depth term charges a spare only above the free
  replacement. Before this the Chiefs read as −18.7 in the Texans' bye week and blocked
  Walker. Tests: test_plan 8a2.
- **IDP never has a market; a verified role is the second source** (10-23). Quay Walker
  was blocked by G5 (Sleeper only) all week while the IDP flex held a corner. A priority-1
  registry add_yes (snap share verified) may take the spare DEF like a Tier-A. The real
  fix — defensive snap share from the usage pull as the second family — is open.
- **A tag is never a drop reason** (Caleb, 2026-09-21: "You are telling me to drop control of players and you have no idea why they missed one week. That's horrible roster management."). O/Q/D/IR/PUP/SUSP/CEL on a Yahoo page is a fact about one week. `wire.dead_spot()` is true only for a long-term designation AND a `roles.json` `drop_ok` entry that records what the injury is and how long (Dell IR-R was one; Jennings O was not). Without that, `gate_drop` BLOCKs (G13-injury), the breakout scanner skips him as a drop, the claim plan skips him, and the card says "why and for how long is NOT on record; not a drop until it is". Verifying the injury — reported cause and expected timeline — is a registry write, done with Caleb present.
- **A market from another week is never applied** (`Projections` week guard, 09-23): Kalshi ladders are kept only when the event ticker's date falls in the current NFL week; game lines only when the kickoff does; the props file only when it was written after the week began; market-readiness counts only this week's events. Before the guard, a week-3 Wednesday priced Sunday's players off week-2 ladders and Goff off week-2 props.
- **Yahoo projections are the fallback, labelled** (`data/yahoo_{league}_wk{W}.csv`, copied off the matchup page): points-only, league-scored by Yahoo, one source family (`yahoo`), boom share unknown. Every call on them is PROVISIONAL (G5 single source, G7 no market) until the market posts. Win probability refuses to compute P(beat opponent) when the opponent has a starter no source prices, rather than overstating it.
- **"Unrostered" is only as current as the LEAGUE read** (Caleb, 2026-09-23: "Fields is not available in BSB. Don't make bad recommendations like that."). The matchup page refreshes my roster and my opponent's; the other ten (BSB) / eight (HH) rosters carry the date they were actually read — `others_pulled` on the snapshot. G1 now BLOCKs any BSB add when that read predates the last Wednesday waiver run (claims processed that the snapshot cannot see), and WARNs any add on a league read older than 24h; the card prints the warning on the tile as "check first". Refreshing availability for a BSB add after Wednesday means reading every roster or the transactions page since the run.
- **The tag counts for nothing — in either direction** (refined 09-23). A merely-tagged player is not a dead spot, but he is not undroppable either: drop candidates are ranked on SEASON value in both leagues, as if healthy, and the gate's G13 is a WARN that says the tag was not counted. Pierce (D) was the HH drop for Fields because Kelce and Henderson showed starter usage of their own and Pierce played 26% of snaps — not because of the D.
- **Two straight weeks of starter usage is the confirmation** (09-23). A Tier-B row (usage says starter, market not caught up) whose PRIOR week's pull also shows starter usage is `held` and becomes an ADD when a clean drop exists that he out-projects this week; otherwise it says exactly what blocks it ("no clean drop left" / "no drop worth less than him"). A third TE, or any add who would sit behind everyone rostered at a position with dedicated slots (flex not counted), is NONE.
- **A player Caleb dropped is not re-proposed** on the same usage pull (`state.recently_dropped`, 7 days; Black 09-21).
- **The card is read on a phone: decisions first, detail folded** (Caleb, 2026-09-25: "a bit overly detailed to scroll through on a phone"). `card._assemble()` reorders the rendered page: DECIDE (every tile that needs an action or a decision within 36h — lineup swaps, adds, withdrawn markets, market cuts on my starters; "Nothing needs a decision right now." when empty) → OUTLOOK (one tile per league: record, rank, PF, projected total, P(beat opponent)/P(beat median), next lock and who locks, Watching: OUT/Q starters and provisional swaps) → collapsed `<details>` sections in the old order (lineups and gate output, provisional calls and holds, market moves, FAB, streaming, breakouts, December, inputs). Nothing is dropped from the page — the gate output is still there verbatim, one tap down. Records come from `state.records` (pump standings, saved on every snapshot).
- **The engine runs in the pump, and the card publishes itself** (v6, 09-26; Caleb: "Is there a better way we could keep the card from being so stale in terms of game results and matchup odds?"). The ffdata workflow unpacks `engine/` (this directory, shipped once as `engine.tar.gz`), symlinks `/home/claude/bsb2` and `/home/claude/ffdata_repo` at the checkout, runs `ffdata_load.py` (`FFDATA_IN_ACTION=1`: no git pull, the checkout is the repo) and `ff.py run`, wraps `lineup-card.html` in a document skeleton and commits it as `docs/index.html`; GitHub Pages serves it at calebgarrett.github.io/ffdata. If the check refuses, the previous card stands and `docs/run.txt` says why. Pulls follow the game week: daily 7 am ET; Thu 7 pm; Fri/Tue 11:45 pm (post-game); Sun 11:30 am; Sun 12:30 pm to 12:30 am every 30 min. Crons are UTC, so after Nov 1 they land an hour earlier ET. Engine code changes reach the repo only by uploading a new `engine.tar.gz` (Caleb, from the phone); data flows only through the pump. The repo's `engine/data` (ledger, state, actuals) is the authoritative record once v6 runs.
- **Live scoring** (09-26). `ffdata_load.game_frac()` reads the fraction played off Yahoo's game text (Q3 5:12 → 0.66, Half → 0.5, End Qn → n/4, OT → 0.97, Final → 1). `actuals/{LG}_wk{W}.csv` carries finals AND games in progress with `final` and `frac`; a live player counts `live pts + projection × (1 − frac)` in the lineup and total, the win-probability sampler keeps only the unplayed share of his spread, and the card shows LIVE with points so far. Live and final players are locked: never proposed in or out.
- **Live guard: an in-game market is a box score, not a projection** (09-27, first Sunday the engine ran mid-games: Treadwell "Kalshi 135 rec yds vs Sleeper 23 (+487%)" became a Tier-A add over the second DEF; LaPorta "cut 20%"; "Douglas over Likely" proposed at 2:20 pm for two 1:00 games). `Projections` drops every Kalshi ladder for a game that has kicked off (`live_events`, `kal_live_dropped`) and removes those teams from readiness; the pregame Sleeper number stands for the unplayed share until Yahoo's final replaces it. `lineup.solve` never proposes a change involving a player whose phase is locked. `steam` reports movement only for games not yet kicked off. A breakout candidate whose game has started gets mechanics saying so (BSB: a Wednesday claim). Note: Yahoo's logged-out matchup page does NOT show live points mid-game (only finals), so the live-scoring blend engages only if that changes; finals still land within the pull after the game.
- **QBs in superflex are depth, not drop fodder** (Caleb, 2026-09-27: "QBs are too valuable in superflex though compared to a flyer WR."). `Wire.gate_drop` G14: in a league with two or more QB-eligible slots (HH: QB + Q/W/R/T), every QB up to one past those slots (QB3 in HH) is bye-week and trade depth and is BLOCKED as the drop for a non-QB add; a fourth QB is fair game; a dead spot or registry drop_ok still overrides. BSB (one QB slot) is untouched. This retracts the Mitchell-for-Stafford tile of 09-27 12:35.
- **Tier A needs a starter's line, and the drop must be worth less than the add** (09-27). "The market agrees" requires the market line itself to clear a starter floor (receiving 35 yds, rushing 40, passing 200), not merely to sit above Sleeper (Treadwell: 26 over 23). A Tier-A add never takes the last clean drop when that player's season value over the wire's replacement at his own position exceeds the add's.
- **Five rules from the first Saturday card** (09-26). A QB starting (gs=1) is not a role change: from usage alone a wire QB is WATCH, never Tier A/B (Maye proposed as a 4th QB). A player Caleb added this week is never the proposed drop (`state.recently_added`; Jameson Williams, added 09-25). A player he dropped in EITHER league is not re-proposed in the other for 7 days (`recently_dropped_anywhere`; Fields, dropped in HH 09-25). A BSB player dropped "To Waivers" since the Wednesday run is a CLAIM that processes Wednesday and cannot play this week, never a free-agent add (`breakout._on_waivers` from the transactions log; Fields sat on waivers Fri 09-18 → Wed 09-23). The weekly upgrade board never proposes a player "over" a starter whose game is final or live (Perine over Lloyd's 3.80). All five are regression cases.
- **Gate controls are stamped fresh** (09-25). The pump has no Friday pull, so a live snapshot is 20h+ old every Friday; the control cases in `test_gate.py` (start/drop/add "should PASS") run against a copy of live state stamped now, because they test mechanics, not the calendar. Staleness itself is still enforced on every real call (G12 WARN for lineups >18h, BLOCK for add/drop) and shown on the card.

- **The unified roster planner runs in shadow** (`lib/plan.py`, 10-04). After `build()` assembles both leagues, `shadow_plan(run)` plans every add/drop/IR/lineup move with ONE objective — J = 1.0·dS_W + 0.8·dS_W1 + 0.3·dS_rest (mean over weeks W+2..17) + 0.1·bench boom − 1.0/add (HH) − bid/10 (BSB) − 0.5/transaction, ship at J ≥ 3 — under the doctrine below as hard rules, each spot used once, and writes `data/plan_{LG}.json` and `data/plan_diff.txt` (plan vs the live card's Decide calls, with the binding reason for every candidate it rejects). `ff.py run` prints the diff. The card is unchanged unless `FF_PLANNER=1`, which makes Plan.moves the only Decide tiles and adds a collapsed 'Considered' section; sanity check 11 then simulates the plan and refuses an illegal one.
- **The outcome ledger scores every call** (`lib/outcomes.py`, 10-04). `ff.build()` ends with one `outcomes_record(run)`: every decision point of the run — each lineup slot (the engine's occupant vs the current one), weekly upgrades and bench swaps, streams and bye covers, IR moves, next-man-up alerts, every Tier A/B breakout row (ADD/WAIT/NONE, tier kept), BSB claims with the recommended bid, and the shadow planner's moves — goes to `data/outcomes/decisions.jsonl`, keyed by (league, week, kind, subject, alternative): a re-run updates the open row, a row is frozen as it stood once its deadline passes (lineup and next-man-up at kickoff, claims at the Wednesday run, the rest at the Tuesday rollover), and a first sighting after the deadline is not a decision. `build()` begins with `outcomes_update()`: the ledger's historical start/add calls are imported once (provenance `ledger`), every decision past its deadline is resolved — followed / overridden (incl. declined) / ignored / moot — lineups from the last snapshot before that player's kickoff IN THAT WEEK (set-based: a permutation is not an override), adds and drops from the transactions log and snapshot diffs inside [created, deadline] — and every horizon whose weeks are complete is scored: lineup = actual(recommended) − actual(chosen), add/drop = V(roster with the add) − V(roster with the drop), V = the hindsight-optimal lineup on actual points, for executed, declined AND ignored calls (a missed add has a cost), at N = 1, 3 and rest-of-season. A week is complete when it has rolled and the pump's stats cover every team on its projection log. Actual points: Yahoo's matchup-page number where printed, else the Sleeper stat line scored in league rules (`score.actual`: BSB exact against Yahoo on 61 player-weeks, K within 0.25; HH offense within ~1, DEF ~3; IDP has no stat feed and is UNAVAILABLE, never 0). Also kept: `claims.jsonl` (bids, won/lost, winner, winning bid), `league_moves.jsonl` (every rival add, when we first flagged him and at what tier, what he scored for the adder), `pwin.jsonl` (P(win) frozen at the first starter's kickoff), `retro_scan.jsonl` / `retro_flags.jsonl` (the replayed breakout scans — a fact about the past, computed once; delete to recompute).
- **The Tuesday edge report** (`ff.py edge`, `lib/edge.py`; a collapsed section on the card). (a) Points left on the bench; the engine's lineup at lock vs a Yahoo autopilot (best lineup by Yahoo's projection at lock), both on actuals — the number that says whether the projection layer has an edge — and actual vs engine (overrides), cumulative with a bootstrap CI over league-weeks (meaningless under four). First reading (weeks 2-3): the engine trails Yahoo's autopilot by 15.0 over two league-weeks and Caleb played the engine's lineup exactly both weeks. (b) Calls by kind: n, followed, hit rate, predicted-vs-realized slope, points gained, cost of calls not followed. (c) Caleb's adds over the man dropped; breakout precision by tier, replayed from the usage pulls, snapshots, Kalshi archive and the pump's trending history as of the moment each pull landed: next-week PPR of B-two-weeks 9.7 (n=11) vs B-one-week 5.6 (n=52), W 6.3, C 7.9 (weeks 1→2 and 2→3; usage-week-1 has no market, so A/B is undetermined there); each league's top-10 pickups and whether we flagged them first. (d) Calibration (below). (e) Rivals: adds, last 7 days, FAB left, DEF adds.
- **Calibration is paired** (`calib.report`, rebuilt 10-04). Every comparison uses only rows where all the sources it compares exist; MAE, RMSE, bias by pair, league and position; a game-clustered bootstrap CI on each MAE difference; the subset where the market changed the number (a Kalshi field and |engine − Sleeper| ≥ 1); Kalshi P(anytime TD) reliability by 10-point bins; P(win) reliability from four league-weeks. A row is pregame only if it was first seen AND last written before kickoff — the pre-fix week-3 log was written after kickoff for 222 of 227 BSB rows — so week 3 comes from `calib_backfill.py`, which installs the pump commit pulled last before each kickoff (Kalshi, Sleeper, ESPN schedule, Yahoo's roster-page projections) in a throwaway copy and runs today's `Projections` with the clock pinned to that pull (`data/proj_log/{LG}_wk3.backfill.csv`; run it only inside the private mount namespace — it overwrites week files). Week 2 cannot be back-filled (the pump's first commit is 09-23); HH week 2's engine-only json is printed on its own line, never paired. Week 3 result: engine v Sleeper MAE diff +0.01 [−0.14, +0.16] over 405 paired player-weeks, 16 games; where the market moved the number (n=91) +0.13 [−0.46, +0.67]. No source has a measurable edge yet.
- **The scenario harness** (`scenarios/`, 10-04). The system suite runs against LIVE rosters, so its cases quietly change what they test; the sanity read only checks invariants on the card it is given. A scenario is a frozen week (`scenarios/_base/data/`, made by `scenarios/freeze.py <name>` from a real week: the ENGINE's data files, Sleeper trimmed to the rostered players + top 30 FAs per position + everyone with real usage, no Kalshi, an empty ledger, `asof.json` stamped with the freeze moment) plus `mutations` (`scenarios/mutate.py`: tag a starter OUT, move the clock past a kickoff, a rival add in the log, a DEF renamed to its city, remove a bench player, others_pulled N hours old, a ladder/props file, a bye, a registry entry, a missing team page, a prior snapshot) and an `expect:` block (contract refused/codes, sanity pass/fail, partial lineup, actions include/exclude, blocked calls with gate codes, counts, card text, planner include/exclude, run-twice idempotence). `scenarios/run.py` (= `ff.py scenarios`) copies the fixture into a temp `FF_ROOT`, pins `FF_NOW`, sets `FF_FAST=1`, points the pump repo at nothing, runs `build()` + card + sanity in a subprocess, and diffs `data/plan.json` (written by every `build()` now: per league the lineup, every action from the current paths with kind/add/drop/slot/when/bid/verdict/gate codes, the blocked calls, the shadow planner's moves and rejections, the Decide tile labels; `ff.py plan-json` prints it). `ff.py check` runs the suite after the gate and system suites (~30 s on two cores), so a scenario failure refuses the card; `known_failure:` marks a real engine bug the harness found and nobody has fixed yet (XFAIL, reported, not blocking — the field comes out when it passes); `status: stub` scenarios carry their expected plan and are listed, not run. `FF_SKIP_SCENARIOS=1` skips the suite; without PyYAML it prints SKIPPED. **FF_FAST trade-off:** a scenario build skips win probability (no P(win) on the Outlook tiles, no win-probability swap calls), the calibration log, rivals (the Tier-A bid falls back to the FAB bands), the playoff simulation, the outcome-ledger update pass and the edge report — none of them changes a Decide call except bids and win-probability swaps, which therefore are NOT covered by scenarios. Paths: every data path resolves through `lib/paths.py` (`FF_ROOT`, default `/home/claude/bsb2`); code is imported from the checkout the entry point lives in; `lib/clock.now()` (and `ts`'s default now) honour `FF_NOW`.
- **Market first.** Kalshi and Vegas outrank every projection. Fantasy prognosticators are amateurs.
- **Individual points matter.** A season projection already contains team context. Environment is never a haircut on a mean and never in a headline. It is for upside, tie-breaks, streaming slots, and speculative adds.
- **Upside on the bench.** Bench spots are judged on *boom share* — the fraction of projected points from touchdowns and defensive big plays. T.J. Watt at 11.7 with 47% boom beats a 20.5-point tackle-volume linebacker on a bench.
- **Two DEFs in BSB are worth it — measured, not assumed** (Caleb, 2026-09-24: "Are we sure 2 DEF spots isn't warranted given how much they can score or earn negative points?"). Weeks 3-9 on posted look-ahead lines, BSB scoring: best-of-two (Vikings + 49ers) beats the Vikings alone by **+1.2 pts/week**; streaming the 6th-best matchup instead (what the wire realistically offers) beats them by +0.7. So the second DEF is worth ~0.5/week over streaming plus two bye weeks covered (MIN 6, SF 8) and the dodge of a negative game. The old "hold ONE defense in BSB" line was my inference and is retired. Rule in code: the spare DEF (lower season value of the pair) is a drop candidate for a **Tier-A** add only; a Tier-B (unpriced) add never takes it. Both DEFs stay; the lineup picks the matchup each week.
- **Spots go to season-changing upside.** Do not carry a spot to insure a streamable bye hole. Week 11 in BSB is a week-10 calendar item.
- **Lineup calls one day out.** Earlier in the week is roster construction.
- **Don't narrate errors. Fix them.** Errors go to the regression suite; the card shows calls.
- **Playoff-first once the team is in** (Caleb, 2026-12-02: "every roster move should be supporting our playoffs chances right now because it's one and done ... every bit of strategy should be towards maximizing those weeks"). When P(playoffs) >= 99.5% the planner's objective switches (`plan.Objective.week_weights`): a roster move is priced on the playoff weeks, each weighted by the chance of playing it — a round sure to be played counts 1.5 (`W_ROUND`), each later round is discounted by 0.6 (`P_ADVANCE`), and a first-round bye removes week 15. What is left of the regular season is worth only its effect on the seed: 0.67 x the win/lose swing in P(bye), floor 0.10. BSB: six teams, seeds 1-2 sit out week 15 (`leagues.BSB.bye_seeds = 2`); Heritage House: eight teams, no byes. The playoff sim prints P(bye) and its swing. Consequences seen the day it shipped: a week-14 bye cover no longer costs a playoff starter (the Aubrey-for-Santos kicker swap and the tight-end cover stopped shipping); the playoff DEF list ranks units on LOW opponent totals (`windows.def_rank`); a second DEF with a playoff schedule is a league-scoped registry hold. Lineups are not roster moves — every week's start/sit is still set to win that week.
- **Don't reach.** A clean negative ("the manager-level December spread is 1.9 points across twelve rosters — noise") is a result.

---

## Timing rule for the December DEF/K edge (Caleb, 2026-09-16)

"Teams will start holding multiple defenses later in the season as they prepare for the
playoffs." So the week-15-17 matchup edge is not collected in December — by then the wire is
picked over. It is collected by getting there **first**:

- **Weeks 1–9:** stream DEF/K freely in BSB (uncapped). In HH a second DEF that is elite on
  the season and strong in the playoff window is already a hold (the Texans).
- **Weeks 8–13:** `ff.py season` prints the PLAYOFF STASH WINDOW — the best week-15-17 DEF
  and K still on the wire, ranked by opponent (DEF) / own (K) implied total. Take the best one
  before the hoarding starts, in both leagues. A second DEF with a playoff schedule becomes a
  hold from here on, capped league or not.
- **Weeks 14–17:** hold; the wire is empty of anything good.

Current week-15-17 DEF ordering by opponent implied total: NE 20.33, GB 20.67, PHI 20.67,
HOU 20.92, LAC 21.25, LV / MIN / PIT / SEA 21.33. HOU is already Caleb's in HH.

## Strategic edges the system computes that opponents do not

- **Line movement and withdrawn markets** (`lib/steam.py`, 2026-09-25). The pump archives every Kalshi pull (`data/kalshi_archive/`). Every rostered player's ladder median (read off the ladder, no fit) is compared with the week's first pull; a move past 15% is reported with who rosters him, and a move against one of my starters becomes a card flag. A player whose markets existed in the previous pull and are gone now, with his game not yet kicked off, is reported as withdrawn = OUT until Yahoo says otherwise (the Sunday 11:30 pull is the inactive list, before the 1:00 lock). First run: Achane +67% rec yds, Rice +47%, Worthy +20%, Kelce +17% between Wednesday and Thursday — a KC/MIA repricing nobody's projection showed.


1. **Kalshi ladders as distributions.** Not lines — full probability distributions per stat, fitted to SSE < 0.01. No devig, no median→mean fudge. Two independent methods (Kalshi, Rotowire) agreed on LaPorta to two decimals.
2. **Usage before projection.** The projection-only board recommended two players who barely played. The usage-first board recommended two who did.
3. **December priced in September.** Look-ahead lines through week 18 give every team's implied total in the fantasy playoffs. LAC is the biggest schedule opening in the league (21st → 7th). And the edge pays in Heritage House (8 of 10 make playoffs) more than BSB (11th of 12 — has to get there first).
4. **IDP environment inverted.** A defender scores off the opponent's plays. Schwesinger is 32nd by own offense and 6th by the number that governs his scoring.
5. **Exact-assignment lineups with Yahoo umbrella eligibility.** Fifteen HH slots including D/DB/DL umbrellas, solved optimally, permutations suppressed.
6. **Positional-fit trades** (`trade2.py`, not yet folded into `ff.py`). Every piece the other side receives must start for them.
7. **The breakout scan** (`ff.py breakout`, in every `run`, on the card). Caleb, 2026-09-16: "Typically there are 3-4 undrafted players who get added this first 1-3 weeks that change seasons or even win the league." They share one trait: a role that arrives before the price. `lib/breakout.py` ranks the unrostered pool on last week's verified usage (share of team snaps / targets / air yards / RB touches), next week's Kalshi or DK line against the Sleeper projection, the preseason rank, and Sleeper's 48-hour trending adds. Tier A = usage says starter and the market agrees (claim). B = usage says starter, market not there yet (the cheap window). C = the crowd is chasing a box score the usage does not back (let them). W = watch, including 'usage says starter but the posted market prices him well under the projection' — market first, always. The scan is a lens, not a claim plan: a Tier A/B that passes the gate two consecutive weeks, or that has a verified injury to the player ahead of him, gets written into `roles.json add_yes` with a priority, which is what puts him at the top of the wire.

---

- **Next man up** (`lib/nextup.py`, 09-26). Depth charts from the last two usage pulls (snap share; RBs on touches; newest weighted double). For each of Caleb's starters and his opponent's whose game has not kicked off: the next man at his position on his NFL team and where he is in this league (free agent / on waivers / owned). A starter who is OUT (Yahoo tag, or Kalshi withdrew his markets on the 11:30 pull) with a free-agent backup becomes a Decide tile with the mechanics and the clean drop. In BSB a never-rostered free agent is Caleb's until his game kicks off.
- **Playoff leverage** (`lib/playoff.py`, 09-26). Every roster's weekly strength (optimal lineup on individual per-week values; BSB season blend ÷ 17, HH this week's projections; byes zeroed per future week), the rest of the regular season simulated 4,000 times (known opponent this week, random pairings after — the league schedule is not on file; BSB vs-median each week; BSB divisions not modelled). Outputs P(playoffs), P|win and P|loss this week (leverage), P at +5 pts/week, top-half seed odds, and every team's odds. Regression: seats conserved, a win never lowers the odds, +5 raises them, a zero roster misses.
- **Rivals** (`lib/rivals.py`, 09-26). Per manager from the transaction logs and rosters: adds, claims, FA pickups, last-7-day adds, FAB spent/left, usual bid, whether he streams DEF, and where his roster is thin (weakest starter under 80% of the league median at the family, or a starter out). The Tier-A bid on a breakout tile is now the bid to beat against the likely field (everyone thin at the position plus habitual bidders — two or more claims or a $5+ bid — each priced at his usual bid; one claim counts at 60% unless he is thin there), bounded by the Tier-B floor and the contested cap. Tier-B claims always take the floor. HH: adds in the last 7 days against the 7-a-week cap (reset day undocumented — stated as such).
- **Calibration** (`lib/calib.py`, 09-26). Every run logs each source's pregame number for every rostered player (`data/proj_log/{LG}_wk{W}.csv`: engine, Sleeper-only via `Projections.line(market=False)`, Yahoo); a row locks at kickoff; a first sighting after kickoff is `post` and never scored. The report joins Yahoo actuals (exact scoring, matchup-page rosters only) and gives n / MAE / bias per source and position, cumulative. Under three weeks it is a report; after that a source measurably worse at a position loses its override there. HH week 2 is back-filled engine-only.
- **Same-game correlation** (`lib/winprob.py`, 09-26). Skill players' samples carry a shared game factor (sd 0.15) and team factor (sd 0.25), idiosyncratic part shrunk 4% so each mean and spread hold; teammates correlate ~0.25-0.35, opposing offences ~0.1. DEF, K, IDP independent (stated). Lineup sd rose ~15% as a result; probabilities are honest rather than overconfident.

## What still needs a person or a browser

- **Yahoo roster pulls.** The live state comes from a Chrome session. When Chrome is unreachable the system runs on the newest snapshot and says how old it is; add/drop calls BLOCK past 30h.
- **The weekly usage pull — now a fixed endpoint, on request.** Sleeper's stats feed `https://api.sleeper.app/stats/nfl/2026/{week}?season_type=regular&position[]={QB|RB|WR|TE}&order_by=off_snp` carries `off_snp`, `tm_off_snp`, `rec_tgt`, `rec_air_yd`, `rec_rz_tgt`, `gs` per player. Only WebFetch reaches it, and WebFetch's summarizer truncates the payload around the 65th object and corrupts long tables, so the protocol is: (1) one subagent per position; (2) extract in small chunks by `off_snp` range, verbatim; (3) repeat every chunk against the same URL with `&v=2` appended (a fresh cache entry = an independent extraction); (4) keep a row only where both agree on every field, break ties with a single-player raw-dict lookup by `player_id`, drop what will not resolve and say so; (5) for the players the truncation hides (low snaps, real targets — the JAX WRs on 09-17), re-order the array with `order_by=rec_tgt` and `order_by=rec_air_yd` and union. Output `data/usage_wk{W}_{POS}.csv`. Trending adds: `https://api.sleeper.app/v1/players/nfl/trending/add?lookback_hours=48&limit=40` (ids; resolve via `/v1/players/nfl/{id}`) → `data/trending_adds.csv`. Route share is not in this feed; beat reporting still supplies it for the registry. Run Monday night or Tuesday after the week's games are in, when Caleb asks.
- **Fetch provenance, learned 2026-09-18.** In a session where a host has not been approved, WebFetch refuses it (PROVENANCE_REQUIRED) and no approval prompt reliably reaches Caleb's phone. A URL Caleb pastes into the chat becomes fetchable — but every later request to that host+path is rewritten to the pasted URL, query string included: paste `/markets` bare and every Kalshi request returns the bare default page (cross-category junk); paste `/markets?event_ticker=X` and every request returns X. So one pasted URL buys exactly one page. A full Kalshi re-pull (14 games × 4-6 series, with cursor pages) is not possible this way; ask for the handful of pages the open calls depend on, and say so. The Wednesday-night ladders remain the working set for the week unless a page is re-pulled by name. Yahoo pages are unaffected (each team/transactions page is its own path and was approved earlier in the session).
- **Getting ALL of Kalshi, automatically (Caleb, 2026-09-18: "it's super valuable data").** The cloud container cannot reach api.elections.kalshi.com (org policy) and WebFetch is a one-page-per-paste instrument (above). Caleb's own computer can, through the desktop bridge. `pull/kalshi_pull.py` (public endpoints, no key, standard library) walks every open event of every NFL prop series and writes the exact CSV `lib/market.py` reads, refusing to report success on a partial pull; `pull/espn_pull.py` does the same for the week's game lines. Run them on the computer with `device_bash`, write the output into a connected folder, stage it into the container, and copy over `data/kalshi.csv` / `data/espn_games.csv` (delete `kalshi.csv.fits.pkl`). Automation, as built 2026-09-18 (Caleb is away from his computer for two weekends, so the cloud has to do it): scheduled task **"NFL market pull — Kalshi ladders + game lines"**, cloud-only, Tue/Thu/Sat/Sun 11:00 UTC (7 am ET). It uses WebFetch with the Wednesday protocol (events per series, then /markets at limit=35 paged by cursor, verbatim, ticker-prefix checked, subagents in parallel) and writes `claude/system/data/kalshi.csv` (only if ≥1500 rows), `claude/system/data/espn_games.csv`, dated copies under `claude/system/data/pulls/`, and `claude/system/data/pulls/last_pull.md`. **It only works if the task is set to "Automatically approve" in the app** — a one-shot test on 09-18 proved an unattended run raises a per-URL permission request that expires unanswered (`claude/system/pull/fetch_test.md`). **Superseded 2026-09-21** — every scheduled cloud pull stalled on a fetch permission prompt (test, two real runs, one manual fire); all triggers are deleted and no scheduled task is to be created again. Caleb, 2026-09-20: "You are burning through a ridiculous amount of usage credits… mostly failing due to permissions or failed web pulls. We need a better model that's more efficient." → "Sounds good."
- **Rosters come from the pump too (v5, 2026-09-24 17:27 UTC).** `pull/yahoo_pull.py` + `pull/yahoo_parse.py` read the logged-out Yahoo pages from GitHub's runner — every team page in both leagues (slots, tags, bye, Yahoo proj), the week's matchup (both lineups, scores, finals) and the transactions log (who added whom, FAB bid, when) — into `data/yahoo/*.csv`. `ffdata_load.py` turns them into a state snapshot per league with `others_pulled` = the pull time (so G1 sees a fresh league read), `yahoo_{lg}_wk{W}.csv` projections for every rostered player, `matchups.json`, `actuals/{lg}_wk{W}.csv` from rows whose game text starts with Final, and merges the transactions into `bsb_transactions.csv` / `hh_transactions.csv`. **The pasted Yahoo links are retired.** Refresh = `python3 ffdata_load.py && python3 ff.py run`, then republish. Parser notes: rows split after stripping `data-tooltip` attributes (the only nested tables); slot from `data-pos`; tag from `ysf-player-status`; the matchup page lists both lineups side by side per row [mine | proj | fan | slot×3 | fan | proj | theirs]; record from `Fw-b Fz-xxl`. GitHub gotcha that cost three runs: **Re-run replays the old file** — a new version needs Run workflow (All workflows ▾ → the workflow → Run workflow ▾).
- **Game lines come from Kalshi too (v3, 2026-09-24).** `KXNFLSPREAD` ("KC wins by over 9.5?", both sides, ~25 strikes), `KXNFLTOTAL` ("over 46.5 points?", ~19 strikes) and `KXNFLGAME` (winner) are full ladders for every game; `market.load_kalshi_games` takes the median of each and derives implied team totals, and `Projections` overlays them on the schedule (kickoffs from ESPN/look-ahead). All 16 week-3 games on Wednesday night, agreeing with ESPN where ESPN had a line (GB −4.5/42.5 vs Kalshi −4.7/42.5). ESPN's scoreboard on the runner returns a calendar-year dump capped at 100 events (one week-3 row) — it is a schedule source now, not the lines source. Readiness still counts PLAYER prop series only. `KXNFLTEAMPTS` on Kalshi is season most/least-points, not team totals.
- **THE DATA PUMP IS LIVE (2026-09-23 15:23 UTC first run): `github.com/calebgarrett/ffdata`, public.** And the container can reach github.com and raw.githubusercontent.com directly — so the load is `python3 ffdata_load.py` (git clone/pull, verbatim bytes, no WebFetch, no summarizer, no truncation), then `python3 ff.py run`. That is the whole refresh: two commands (rosters, tags and finals come from the pump since v5). First run: 1,645 Kalshi markets over 58 week-3 events (381 fitted ladders, 20 of 32 teams priced on a Wednesday), 3,305 Sleeper offense and 4,604 IDP projections, 80 trending adds/drops. ESPN failed on the runner (no espn_games.csv) — the loader falls back to the week's rows of the look-ahead lines file, labelled and carrying the source file's age. The week's usage stats came back empty because v1 pulled the CURRENT week; **workflow v2** (in `claude/system/ffdata/`, and on the setup page's "Update to v2" section) pulls W-1 and W with three orderings unioned, and hardens ESPN. Until Caleb installs v2 the breakout scan runs on the newest usage on disk and says how stale it is. Workflow runs are checked in the GitHub app (Actions tab, green check / red X); api.github.com is 403 from the container.
- **The data pump as designed: GitHub Actions repo `ffdata` (built 2026-09-21, package mirrored at `claude/system/ffdata/`, zip delivered to Caleb).** The pulling moves entirely out of this session. A public GitHub repo runs `pull/kalshi_pull.py`, `pull/espn_pull.py`, `pull/sleeper_pull.py` (projections in the engine's format, per-position stats with `off_snp/tm_off_snp/rec_tgt/rec_air_yd/rec_rz_tgt/gs` plus actual points, 48-h trending adds/drops) and `pull/digest.py` on cron `0 11 * * 0,2,4,6` + `30 15 * * 0` (7 am ET Tue/Thu/Sat/Sun, 11:30 am ET Sunday) and commits the results. Digest writes one compact ladder file per event (`data/kalshi/<EVENT>.csv`: ticker,yes_bid,yes_ask,last_price,volume; each ≤9 KB so WebFetch's summarizer cannot truncate it), splits any Sleeper file over 9 KB into `_partN` files, and writes `data/index.txt` listing every file's raw URL. Because a URL that appears in a prior fetch result becomes fetchable, the session's whole protocol is: Caleb pastes the raw `index.txt` URL ONCE; fetch it; every listed file is then readable one WebFetch each, verbatim, no prompts. Cost per refresh: ~1 fetch per game-stat ladder actually needed (usually 6-12) + 1 per Sleeper part + 1 for espn_games, no subagents, no retries, no waits. Loader still to write: ingest `data/kalshi/<EVENT>.csv` (fill event/series/title from the ticker; title is optional for the fitter) and the Sleeper parts into `data/`, then delete `kalshi.csv.fits.pkl`. Until Caleb is at a computer to set up the repo: cheap mode — Yahoo matchup pages (`week=` always) and pasted Kalshi links only.
- **Actuals (Caleb, 2026-09-18: "shouldn't the card update projections with results?").** Yes. Source: the Yahoo MATCHUP page, `/f1/<league>/matchup?week=<W>&mid1=<my team id>` (BSB 7, HH 6) with a cachebust — it lists both lineups with each player's game status ("Final L 31-41 @ Buf") and the week's fantasy points, and the two totals reconcile (OVERKILL 20.90 + 17.20 = 38.10). The TEAM page's points column is NOT reliable: the same read gave 30.80/27.00 (wrong, does not reconcile) and later ranking columns. Copy the matchup page's final rows verbatim into `data/actuals/{league}_wk{W}.csv` (owner,slot,player,tm,status,pts,final). `lib/actuals.py` loads it; `lineup.solve(actuals=)` replaces the projection, locks the slot and never proposes a change involving a final player; `winprob.evaluate(actuals=)` treats a final score as a constant; the card shows FINAL rows and 'scored + projected' in the header. Read the matchup page on every check once a game has finished. Only my team and my opponent carry actuals; the other teams' finished players run on projections in the median (stated on the card).
- **The injury report.** 'The starter ahead of him is out' is the strongest single breakout signal (Higgins → Hutchinson) and is still not a feed: ESPN's and CBS's injury pages need a site approval in this session. Pull on request with Caleb present, write the verified role change into `roles.json`.
- **Win probability, not mean** (`ff.py win`, in every `run`, a tile per league on the card). Caleb, 2026-09-17: everyone is savvy, get one to three steps ahead in the lineup. `lib/winprob.py` samples every rostered player in the league 6,000 times — from the posted Kalshi ladder where one exists (inverse CDF through the strikes, nothing fitted), around the Sleeper mean where not (Poisson counts, gamma CV 0.55 yards, stated) — sums every team's current starters, and scores my current lineup, the mean-optimal lineup and every legal bench swap on P(beat opponent) and, in BSB, P(beat the league median). A swap is called only at +3 points of combined win probability. Opponents come from `data/matchups.json`, read off the Yahoo team page each week. Not modelled: same-game correlation.
- **No 2-for-1 where Caleb gives up the best overall asset** (Caleb, 2026-09-24, on Regulators' London-for-Love offer and my Love+Wicks counter idea). The best single asset in a deal has to land on his side. Incoming offers still get a numbers answer; counters that depth-for-star him are never proposed.
- **Trades are off.** Caleb, 2026-09-17: everyone in these leagues is savvy, trades do not happen, spend nothing on them. `lib/trade.py` exists (projection-vs-market gaps across rosters, persisted in `data/gaps/`) but is not run and not on the card.
- **The FAB ladder.** `lib/fab.py` reads the winning bids off `data/bsb_transactions.csv` (Yahoo transactions page, 'Added Players' view, shows the $ on every processed claim) into bands the breakout card quotes: Tier B = floor, Tier A = beats every bid but the whale's, contested = whale + 1. Re-pull the transactions page after each Wednesday run.
- **BSB plays vs Median.** Seen on the team page 09-17: 'Loss Week 1 vs Median', record 0-2-0 after one week. Two results a week, one against the opponent and one against the league median score. Half the record is pure scoring.
- **Division standings in BSB.** Six of twelve make the playoffs, division winners advance but seed by overall record, three divisions. A weak division is a path to January that does not require out-scoring eight teams. Not yet read.

---

## Files

```
ff.py                 entry point
lib/clock.py          one clock (ET)
lib/state.py          live state, snapshots, staleness
lib/ledger.py         every call with a status; reconciliation
lib/project.py        stat lines with provenance, market-first
lib/score.py          one scorer, both leagues (dispatches to scoring.py / hh_score.py)
lib/lineup.py         exact assignment, diffed against live slots
lib/wire.py           pool by subtraction, audit, usage-first ranking, claim plan
lib/usage.py          weekly usage pull as shares of team (snap / target / air / RB touch)
lib/breakout.py       breakout scan: role before price, tiers A/B/C/W
pull/kalshi_pull.py   full Kalshi NFL ladder pull (runs on Caleb's computer via the bridge)
pull/espn_pull.py     ESPN scoreboard lines pull (same)
../ffdata/            the GitHub Actions data pump (kalshi/espn/sleeper pulls + digest + workflow); project: claude/system/ffdata/
ffdata_load.py        git-clone the pump and install this week's files into data/ (run before ff.py run)
merge_kalshi.py       merge one verbatim page into data/kalshi.csv by player block
lib/winprob.py        win probability from the ladders: P(beat opponent), P(beat median), every bench swap
lib/steam.py          line movement since the week's first pull; markets withdrawn = inactives
lib/trade.py          (not run) projection-vs-market gaps across every roster
lib/fab.py            FAB ladder from the league's own transaction log
lib/gate.py           twelve checks
lib/facts.py          one per-player fact table per league (evidence only, pure) — the planner's input
lib/plan.py           the unified roster planner (SHADOW, 10-04): mechanics, spot pool, candidates, objective J, hard rules, solve
lib/outcomes.py       the outcome ledger: decisions / resolutions / outcomes / claims / league moves (data/outcomes/*.jsonl)
lib/edge.py           the Tuesday edge report (text + the card's collapsed section)
calib_backfill.py     pregame projection log for a past week from the pump's git history (namespace only)
test/test_outcomes.py outcome-ledger regressions on a synthetic league (30 cases)
test/test_calib.py    paired-calibration regressions (13 cases)
test/test_plan.py     planner regressions on synthetic leagues (53 cases)
lib/contract.py       the input contract: manifest + C1-C17, run first by ff.build() and per pump file by ffdata_load.py
lib/rules.py          one designation vocabulary, one lock predicate, one BSB waiver run, atomic registry/ledger writes
lib/ts.py             one timestamp parser (tz-aware ET out; naive only from declared sources)
lib/paths.py          one root: FF_ROOT -> data paths (default /home/claude/bsb2)
scenarios/            the scenario harness: _base (frozen week), sNN_*/scenario.yaml, run.py, freeze.py, mutate.py
test/test_contract.py contract regressions on real failing inputs (fixtures: test/fixtures/contract/, make_fixtures.py)
lib/names.py          canonical keys, phantom audit
lib/windows.py        December environment from look-ahead lines
lib/card.py           the generated card
lib/leagues.py        both rule sets
lib/market.py         Kalshi ladder fitting, Vegas lines, DK props
test_gate.py          17 gate regressions
test/test_system.py   27 system regressions
data/roles.json       the verified role registry
data/ledger.json      the decision ledger
data/state/<LG>/      roster snapshots
data/lines_wk*.csv    posted lines, weeks 3–18
data/kalshi.csv       fitted ladders
data/sleeper_*.csv    stat lines (offense, IDP, K/DEF)
```
