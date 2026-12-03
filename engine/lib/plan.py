"""UNIFIED ROSTER PLANNER — one decision layer for every roster move, both leagues.

Before this module every decision block (breakout.scan, Wire.upgrade_board /
bench_board / stream_board, and the week_upgrade / stream / stream_holes / IR /
next-man-up blocks in ff.build) both gathered evidence AND made a move: each picked
its own drop or open spot, measured value its own way (week points, season VOR,
implied totals, usage tier), checked only some rules, and they ran in build() order
so the first took the shared resources. Conflicts were patched pairwise. Here:

  Facts (lib/facts.py)     what is true about each player — evidence only
  Mechanics                what Yahoo lets Caleb do, when (every entry says verified or not)
  SpotPool                 the roster spots a move can use, each usable ONCE
  Candidates               who might be added and why (evidence only, merged per player)
  Objective J              one value measure for every (candidate, spot) pair
  Hard rules               infeasible pairs, each with the rule that binds
  Solve                    Hungarian with a no-move column, budgets, joint re-evaluation,
                           then the week-W lineup on the post-move roster

THE OBJECTIVE, per (candidate, spot) pair — every term is printed on every move:

  J = 1.0 * dS_W  +  0.8 * dS_W1  +  0.3 * dS_REST  +  0.1 * dBOOM
      - k_acq * acquisitions  - k_fab * bid / 10  - k_churn * transactions

  dS_t     optimal-lineup points after minus before in week t (lineup.optimal_points,
           Yahoo's locks pinned in week W; a move that takes effect after the week rolls
           — a claim, a week-locked drop — contributes 0 to dS_W)
  dS_W1    the same for week W+1 (byes and long-term tags zeroed)
  dS_REST  the MEAN over weeks W+2..17 of dS_t on rest-of-season per-week values with
           each week's byes zeroed — i.e. the sum divided by the number of rest weeks,
           one week-equivalent (REST_NORM = 'mean'). With W_REST = 0.8 (10-06; 0.3 let a season-long starter look cheaper than a one-week kicker) the whole rest of
           the season counts as 0.3 of an average week.
  dBOOM    bench upside: sum over active players NOT in the W+1 optimal lineup of
           boom share x rest-of-season per-week value, after minus before
  k_acq    HH: 1.0 per add (7 a week); BSB: 0
  k_fab    BSB: 0.1 per FAB dollar bid (bid / 10); HH: 0
  k_churn  0.5 per Yahoo transaction (an add/drop is one; an IR move is one)

A move ships when J >= 3.0 (SHIP_J). A hole (a slot with nobody to fill it in W or
W+1) clears it easily: the empty slot is a full player's points in dS. IR moves of a
verified season-ending player into a free IR slot ship regardless of J (doctrine:
'IR, not drop' — it costs nothing and frees a spot). Lineup changes on the
post-move roster ship like today's lineup calls: firm unless inside the 1.5-point
noise band or before the market posts (an OUT starter's replacement is firm).

HARD RULES (a pair that breaks one is infeasible; the binding rule is reported):
  roster <= slots + bench (every add needs a spot); IR <= IR slots and the player's
  tag is IR-eligible (IR/IR-R/PUP/PUP-R firm; O is ASK — unverified); Yahoo's week-lock
  (a started player moves only after the week rolls); mechanics (BSB claims vs free
  agents, HH in-progress games); FAB and HH acquisition budgets; gate G1 owned,
  G2 designation, G9 declined, G11 registry, handcuffs (G3), G14 superflex QB, state age
  (G12) — every add passes Wire.gate_add, every drop Wire.gate_drop with usage; no drop
  of a player Caleb added <= 7 days ago; no add of a player he dropped <= 7 days ago in
  either league; a tag is never a drop reason (values are 'as if healthy'; only a
  verified registry dead spot is worth 0); the spare DEF/K (lower season value, not a
  hold) is a spot only for a Tier-A add or a same-family stream; a sole DEF/K only for a
  same-family swap; a DEF/K stream that is not a hole never costs a real bench player;
  HH's elite second DEF is a registry hold; finished/live players never move; each spot
  once; Tier-B with one week of usage -> open / IR / dead spot only; Tier-B with two
  weeks -> a plain drop only if he out-projects it this week; Tier-A never takes a plain
  drop worth more over replacement than he is; a breakout add who would sit behind
  everyone at a position with dedicated slots is not a move.

Pure: plan() reads the run and the facts; it writes nothing. ff.py's shadow wiring
writes data/plan_{LG}.json and data/plan_diff.txt.
"""
import json
import numpy as np
from scipy.optimize import linear_sum_assignment
from . import clock as C, rules as RU, lineup as LU
from .facts import Facts, Fact, IR_TAGS

# ------------------------------------------------------------------ weights (read these)
W_NOW, W_NEXT, W_REST, W_BOOM = 1.0, 0.8, 0.8, 0.1
K_DEPTH = 0.2                     # per point/wk of rest-of-season value a cut BENCH player carried (depth lost, 10-18)
W_PLAY = 0.6                      # x P(playoffs): extra weight on weeks 15-17 — a team that is in only wins by being strongest THEN (10-18)
PLAYOFF_WEEKS = (15, 16, 17)
# PLAYOFF-FIRST (Caleb, 12-02: "every roster move should be supporting our playoffs chances right
# now because it's one and done ... every bit of strategy should be towards maximizing those weeks").
# Once the team is IN (P(playoffs) >= CLINCH_P) a roster move is judged on the weeks it can lose the
# title in, each weighted by the chance of playing it: a round you are sure to play counts W_ROUND,
# later rounds are discounted by P_ADVANCE per round already survived, and a first-round bye removes
# week 15. What is left of the regular season is worth only what it does to the seed: SEED_K x the
# win/lose swing in P(bye), never below SEED_FLOOR (a full lineup is still worth fielding).
# Lineups are not roster moves: every week's start/sit is still set to win that week.
CLINCH_P = 0.995
W_ROUND = 1.5
P_ADVANCE = 0.6
SEED_K = 0.67
SEED_FLOOR = 0.10
K_ACQ = {'HH': 1.0, 'BSB': 0.0}
K_FAB = 0.1                       # per dollar that eats into the FAB reserve (rules.fab_reserve)
K_FAB_TIE = 0.01                  # per dollar above it: a tie-break, not a cost
K_CHURN = 0.5                     # per Yahoo transaction
SHIP_J = 3.0
# QB2 insurance in a one-QB league (Caleb, 10-24: "given how important QB is, is it not
# worth keeping a backup?"). The objective's point terms never see a backup who never
# starts, so a locked-in playoff team would carry none. The insurance value is explicit
# and modest: each remaining week, P(the starter misses it) x (the backup's value minus
# the free replacement that week), with the free replacement worth half from week 13
# on, when every contender has stashed the spare QBs. Only when the roster has ONE QB.
INS_P_MISS = 0.06        # a QB misses roughly one game in 17; an assumption, not a measurement
INS_DEC_WEEK = 13        # from here the free replacement is discounted
INS_DEC_REPL = 0.5
HOLE_BYE_UPGRADE = 3.0            # a bye man is cut for his own cover only when the cover beats him by this much per week (11-05)
HOLE_VOR_MAX = 1.0                # a DEF/K hole may take a bench player this far (or less) above replacement at his position (10-28)
RIVAL_DROP_MIN_SEASON = 100.0     # a real role: a manager who let one go after his last game knows something (10-25)
DEPTH_MARGIN = 3.0                # a depth add must clear the weakest bench player by this much per week (rest of season)
STICKY_J = 0.5                    # a (add, spot) pair already on the published plan keeps it unless another beats it by this much (10-13: Jennings <-> Hutchinson flip between pulls)
DK_SWAP_MARGIN = 1.0              # a non-spare DEF/K is cut one-for-one only for a unit this much better rest-of-season (/wk) (11-10: the Vikings)
REST_NORM = 'mean'                # dS_REST = sum over weeks W+2..17 / number of those weeks
NOISE = LU.NOISE
GAME_H = 4.0
BIG = 1e9


class SpotReused(Exception):
    pass


# ================================================================== mechanics
class Mechanics:
    """What Yahoo lets Caleb do, and when. Every entry carries verified True/False."""

    def __init__(self, facts):
        self.f = facts
        lg = facts.league
        if lg == 'BSB':
            self.entries = [
                dict(rule='A never-rostered free agent is free until his game kicks off', verified=True,
                     text='RUNBOOK next-man-up; Fields/Jets cases'),
                dict(rule='A player whose game has kicked off this week is on waivers until the Wednesday run; claim by Tue 11:59 pm, bid from lib/fab + lib/rivals bid_for',
                     verified=True, text='RUNBOOK 09-27 live guard; rules.waiver_run_at (the log\'s actual run time, else Wed 06:00)'),
                dict(rule='A player dropped To Waivers is a claim until the run', verified=True, text='breakout._on_waivers (Fields 09-18 -> 09-23)'),
                dict(rule='Tue 07:00 -> Wed run: every unrostered player who played last week is a claim', verified=True, text='rules.bsb_claims_open (Jets DEF 09-29)'),
                dict(rule='A started player is locked until the week rolls; finished/live players never move', verified=True, text='Burns 09-28'),
                dict(rule='A benched player whose game is over cannot be dropped before the week rolls', verified=False,
                     text='not verified on Yahoo — treated as week-locked (the conservative reading)'),
                dict(rule='No IR slot; FAB $100, no acquisition cap', verified=True, text='leagues.BSB'),
            ]
        else:
            self.entries = [
                dict(rule='Free agents are immediate unless his game is in progress', verified=True, text='leagues.HH waivers; breakout._kicked'),
                dict(rule='7 acquisitions per week, counted from the most recent Tuesday 07:00 ET', verified=False,
                     text='the reset day is not documented for this league — Caleb\'s Adds on the log since Tue 07:00'),
                dict(rule='A player dropped To Waivers sits on waivers 1 day', verified=False, text='league setting "1-day, rolling"; the exact window is not verified'),
                dict(rule='3 IR slots; the player must carry an IR / IR-R / PUP / PUP-R tag', verified=True, text='Yahoo help SLN28136 (as recorded in roles.json)'),
                dict(rule='An O tag is IR-eligible', verified=False, text='roles.json says "O or IR"; not verified on this league\'s settings — the firm plan treats IR as tag-only and O as ASK'),
                dict(rule='A started player is locked until the week rolls; finished/live players never move', verified=True, text='Burns 09-28'),
                dict(rule='A benched player whose game is over cannot be dropped before the week rolls', verified=False,
                     text='not verified on Yahoo — treated as week-locked (the conservative reading)'),
            ]

    # ---- the clock for an add
    def acquire(self, c, tier=None, cand=None):
        """-> dict(kind fa|claim|after_game, eff W|W+1, at, deadline, label, verified, bid)
        c is the player's Fact; cand the planner Candidate (firm / srcs drive the bid)."""
        f = self.f; now = f.now
        self._cand = cand
        ow = c.on_waivers
        if f.league == 'BSB':
            if ow:
                eff = 'W' if (ow['until'] < f.week_start_next and c.kick and c.kick > ow['until']) else 'W+1'
                bid = self.bid(c, tier)
                return dict(kind='claim', eff=eff, at=ow['until'], deadline=_tue_night(ow['until']), bid=bid,
                            label=f'claim by Tue night (${bid})', why=ow['why'], verified=True)
            return dict(kind='fa', eff='W', at=None, deadline=(c.kick if c.kick and c.kick > now else None), bid=None,
                        label='now', why='never-rostered free agent: free until his kickoff', verified=True)
        if ow:
            return dict(kind='claim', eff='W', at=ow['until'], deadline=None, bid=None,
                        label='after the 1-day waiver clears', why=ow['why'], verified=False)
        if c.kick and c.kick <= now < c.kick + C.dt.timedelta(hours=GAME_H):
            end = c.kick + C.dt.timedelta(hours=GAME_H)
            return dict(kind='after_game', eff='W', at=end, deadline=None, bid=None, label='after game',
                        why='his game is in progress — addable when it ends', verified=True)
        return dict(kind='fa', eff='W', at=None, deadline=None, bid=None, label='now', why='free agent, immediate', verified=True)

    def deferred(self, c, tier=None):
        """The same add made once the week rolls (Tuesday 07:00)."""
        f = self.f
        if f.league == 'BSB':
            run = RU.waiver_run_at(f.week + 1)
            bid = self.bid(c, tier)
            return dict(kind='claim', eff='W+1', at=run, deadline=_tue_night(run), bid=bid,
                        label=f'{_next_tue(f)} — claim by Tue night (${bid})',
                        why='after the week rolls every unrostered player who played is a claim until the Wednesday run', verified=True)
        return dict(kind='fa', eff='W+1', at=f.week_start_next, deadline=None, bid=None, label=_next_tue(f),
                    why='after the week rolls (counts against next week\'s 7)', verified=False)

    def release(self, d):
        """-> dict(ok_now, at, lock_at, label) for dropping / IR-ing one of my players."""
        if d is None: return dict(ok_now=True, at=None, lock_at=None, label='')
        if d.locked or d.final or d.live:
            return dict(ok_now=False, at=self.f.week_start_next, lock_at=None,
                        label=_next_tue(self.f), why=f'{d.name} has played or kicked off this week — Yahoo locks him until the week rolls')
        return dict(ok_now=True, at=None, lock_at=d.lock_at, label='')

    def bid(self, c, tier):
        """BSB claim amount. Tier A: clear the field (rivals model / ladder band), the
        reserve is exactly for him. Firm Tier B / hole cover: the league's 75th-pct
        winning bid, spent only from the money above the reserve. Else the floor."""
        if self.f.league != 'BSB': return None
        t = tier if tier in ('A', 'B') else 'B'
        left = self.f.fab_left
        try:
            from . import fab as F
            fab = F.model()
        except Exception:
            fab = {}
        bands = fab.get('bands') or {}
        if t == 'A':
            b = None
            prof = self.f.rivals
            if prof is not None:
                try:
                    from . import rivals as RV
                    b = int(RV.bid_for(prof, c.fam, t, fab=fab)['bid'])
                except Exception:
                    b = None
            if b is None: b = int((bands.get('A') or {}).get('bid', 1))
            return max(1, min(b, left)) if left is not None else b
        cd = getattr(self, '_cand', None)
        firm = bool(cd is not None and (cd.firm or ('hole' in (cd.srcs or set())) or ('nextup' in (cd.srcs or set()))))
        # the band-B dollar is for usage NOBODY else has priced; a name on Sleeper's 48-hour
        # trending adds is one the room is bidding on tonight (11-10: Estime, the week's
        # consensus RB add, at $1 would never process) — clear the ladder's top decile
        trending = cd is not None and c.key in self._trending_adds()
        if not firm and not trending:
            return int((bands.get('B') or {}).get('bid', 1))
        want = RU.fab_bid_firm(fab.get('bids'), pct=(RU.FAB_TREND_PCT if trending else RU.FAB_FIRM_PCT))
        if trending: want = max(want, RU.fab_bid_firm(fab.get('bids')))
        if left is None: return want
        spendable = max(1, left - RU.fab_reserve(self.f.week))
        return max(1, min(want, spendable))

    def _trending_adds(self):
        if '_trend' not in self.__dict__:
            try:
                from .breakout import _trending
                self._trend = set(_trending()[0])
            except Exception:
                self._trend = set()
        return self._trend

    def fab_cost(self, bid):
        """J cost of a bid: dollars that eat into the reserve cost K_FAB each; dollars
        above it are nearly free (unspent FAB is worth nothing in January)."""
        bid = bid or 0
        if not bid: return 0.0
        left = self.f.fab_left
        if left is None: return K_FAB * bid
        free = max(0, left - RU.fab_reserve(self.f.week))
        return K_FAB * max(0, bid - free) + K_FAB_TIE * bid

    def ir_eligible(self, d):
        """True (firm) / 'ask' (O tag: unverified) / False."""
        if self.f.cfg.ir_slots <= 0: return False
        if d.designation in IR_TAGS: return True
        if d.designation == 'O': return 'ask'
        return False

    def as_list(self):
        return [dict(e) for e in self.entries]


def _tue_night(run_at):
    """The claim deadline for a Wednesday run: Tuesday 11:59 pm ET."""
    d = (run_at - C.dt.timedelta(days=1)).date()
    return C.dt.datetime(d.year, d.month, d.day, 23, 59, tzinfo=C.ET)


# ================================================================== spots
class Spot(dict):
    __getattr__ = dict.get


class SpotPool:
    """Open spots, IR-move spots, spare / sole DEF-K spots and clean drops. Each once."""

    def __init__(self, facts, mech):
        self.f, self.m = facts, mech
        self.spots, self.excluded, self.ir_moves = [], [], []
        self.taken = {}
        f = facts
        for i in range(f.open_spots):
            self.spots.append(Spot(id=f'open{i + 1}', kind='open', tier=-1, fact=None, label='an open roster spot', fam=None))
        # IR moves: a verified season-ending player (registry ir) with a free IR slot
        n_ir = 0
        ir_bound = set()
        for k in f.mine_keys:
            d = f.mine[k]
            if d.slot == 'IR' or not d.registry.ir: continue
            if f.ir_free <= n_ir:
                self.excluded.append((d, 'registry says IR, but no IR slot is free'))
                continue
            el = mech.ir_eligible(d)
            ir_bound.add(k)
            if el is True:
                n_ir += 1
                self.spots.append(Spot(id=f'ir:{k}', kind='ir', tier=-1, fact=d, fam=None, ir='firm',
                                       label=f'the spot {d.name} frees (IR move first)'))
            elif el == 'ask':
                n_ir += 1
                self.ir_moves.append(dict(fact=d, status='ask'))
            else:
                self.ir_moves.append(dict(fact=d, status='not_tagged'))
        # spare DEF/K: the lowest rest-of-season value of two or more, not a hold (11-10: by
        # the realized season, not the preseason number — the Vikings were the spare's
        # alphabetical neighbour, never the spare). The others are 'swap' spots: a
        # one-for-one for a BETTER unit only (pair_block).
        spare = {}
        self.n_dk = {}
        for fam in ('DEF', 'K'):
            pair = [f.mine[k] for k in f.mine_keys if f.mine[k].fam == fam and f.mine[k].slot != 'IR' and not f.mine[k].registry.hold]
            allfam = [f.mine[k] for k in f.mine_keys if f.mine[k].fam == fam and f.mine[k].slot != 'IR']
            self.n_dk[fam] = len(allfam)
            if len(allfam) >= 2 and pair:
                pair.sort(key=lambda x: (x.ros_pw or 0.0, (f.season.get(x.key) or {}).get('pts') or 0.0, x.pts_w or 0.0, x.key))
                spare[fam] = pair[0].key
        # the QB2 in a one-QB league (11-18, Caleb: "douglas has been a really good wr, are we
        # sure he is the drop?" — Herbert for the Stafford bye named DeMario Douglas, 15+ in
        # four of his last six, while Mayfield, the hurt QB2 Herbert replaces, was not a spot:
        # the drop gate blocked him on one source). Two QBs for one slot: the lower one is the
        # spare — a QB-for-QB swap spot, and the only spot a third QB may take.
        self.spare_qb = None
        if sum(1 for sl in f.cfg.slots if 'QB' in f.cfg.accepts[sl]) == 1:
            qbs = [f.mine[k] for k in f.mine_keys if f.mine[k].fam == 'QB' and f.mine[k].slot != 'IR']
            free = [q for q in qbs if not q.registry.hold and not q.recently_added and not (q.final or q.live)]
            if len(qbs) >= 2 and free:
                top = max(qbs, key=lambda q: (q.ros_pw or 0.0, q.key))
                cand = [q for q in free if q.key != top.key]
                if cand: self.spare_qb = min(cand, key=lambda q: (q.ros_pw or 0.0, q.key)).key
        f.spare_qb = None
        for k in f.mine_keys:
            d = f.mine[k]
            if d.slot == 'IR' or k in ir_bound: continue
            why = self._why_not(d)
            if why and k == self.spare_qb and why.startswith('gate: '):
                g = d.get('_gate')
                if g is not None and all(gg.startswith(('G3', 'G5')) for gg, s_, m in g.checks if s_ == 'BLOCK'):
                    why = None                                # thin data on a QB2 does not protect him from a better QB2
                    # ...and the gate on record says so: G3/G5 are WARNs for a QB-for-QB swap (the
                    # card's sanity read refuses an action tile that carries a BLOCK)
                    g.checks = [(gg, ('WARN' if (s_ == 'BLOCK' and gg.startswith(('G3', 'G5'))) else s_),
                                 (m + ' — a QB-for-QB swap: judged against the QB who replaces him' if (s_ == 'BLOCK' and gg.startswith(('G3', 'G5'))) else m))
                                for gg, s_, m in g.checks]
            if why:
                self.excluded.append((d, why)); continue
            if k == self.spare_qb:
                self.spots.append(Spot(id=f'drop:{k}', kind='spare', tier=2, fact=d, fam='QB', label=d.name, gate=d.get('_gate'), n_fam=2))
                f.spare_qb = k                                # the rule 'a third QB takes the QB2's spot' holds only when that spot exists
                continue
            if d.fam in ('DEF', 'K'):
                kind = 'spare' if spare.get(d.fam) == k else 'swap'
                # one slot, two units is insurance; a THIRD is a dead roster spot (11-10: three
                # BSB defenses while the RB1 sat O for two weeks) — any add may take the spare
                tier = 0 if (kind == 'spare' and self.n_dk.get(d.fam, 0) >= 3) else 2
            else:
                kind = 'drop'
                tier = 0 if d.registry.dead else 1 if d.registry.drop_ok else 3
            self.spots.append(Spot(id=f'drop:{k}', kind=kind, tier=tier, fact=d, fam=d.fam,
                                   label=d.name, gate=d.get('_gate'), n_fam=self.n_dk.get(d.fam)))
        # ties fall on the cheaper man, never on the alphabet (11-10: DST:MIN sorted first)
        self.spots.sort(key=lambda s: (s.tier, (s.fact.ros_pw or 0.0) if s.fact is not None else -1.0, s.id))

    def _why_not(self, d):
        """Why my player is not a clean drop (None if he is)."""
        if d.registry.hold: return 'registry HOLD — ' + (d.registry.call or '')[:80]
        if d.registry.handcuff: return f'handcuff to {d.registry.handcuff}'
        if d.recently_added: return f'you added him {d.recently_added} (<= 7 days) — your decision, not the spot'
        if d.final or d.live: return 'his game is final / live — finished and live players never move'
        if d.usage_now == 'start' and not d.registry.dead and not d.registry.drop_ok:
            return 'starter-level usage in his own right (' + (d.usage_now_rule or '') + ')'
        g = self.f.gate_drop(d)
        d['_gate'] = g
        if g is not None and g.verdict == 'BLOCK':
            return 'gate: ' + '; '.join(f'{gg} {m}' for gg, s_, m in g.checks if s_ == 'BLOCK')[:160]
        return None

    def take(self, spot_id, by):
        if spot_id in self.taken:
            raise SpotReused(f'{spot_id} already taken by {self.taken[spot_id]} (asked by {by})')
        self.taken[spot_id] = by

    def by_id(self, sid):
        return next((s for s in self.spots if s.id == sid), None)


# ================================================================== candidates
class Candidate(dict):
    __getattr__ = dict.get


def _merge(cands, key, fact, reason):
    c = cands.get(key)
    if c is None:
        c = cands[key] = Candidate(key=key, fact=fact, reasons=[], tier=None, held='', hole=False, srcs=set(),
                                   firm=False, name=(fact.name if fact else reason.get('name', key)))
    c.reasons.append(reason)
    c.srcs.add(reason['src'])
    if reason.get('tier') in ('A', 'B'):
        if c.tier is None or reason['tier'] < c.tier: c['tier'] = reason['tier']
    if reason.get('held'): c['held'] = reason['held']
    if reason.get('hole'): c['hole'] = True
    if reason.get('firm'): c['firm'] = True
    return c


def produce(facts, ev):
    """Evidence -> candidates (one per player, several reasons). No drops, no verdicts."""
    f = facts
    cands = {}
    W, W1 = f.week, f.week + 1
    # 1. breakout tiers A/B (reuse breakout.scan rows)
    for x in ev.get('breakout_rows') or []:
        if x.get('tier') not in ('A', 'B'): continue
        fa = f.fa(x['key'])
        _merge(cands, x['key'], fa, dict(src='breakout', tier=x['tier'], held=x.get('held') or '', name=x.get('name'),
                                         in_pool=bool(x.get('in_pool')), ahead=bool(x.get('ahead')),
                                         text=f"breakout tier {x['tier']}: {x.get('usage', '')}; {x.get('market', '')}"
                                              + (f"; held ({x['held']})" if x.get('held') else ''),
                                         vor=x.get('vor')))
    # 2. weekly upgrades (Wire.upgrade_board: best FA vs the weakest current starter)
    for u in ev.get('upgrades') or []:
        k = u['add']['key']
        _merge(cands, k, f.fa(k), dict(src='upgrade', text=f"{u['fam']} weekly upgrade: {u['add']['name']} {(u['add'].get('week') or 0):.1f} vs starter {u['over']['player']} {(u['over'].get('pts') or 0):.1f}"))
    # 3. holes in W and W+1 at ANY position (a slot nobody on the roster can fill: bye or out)
    for t in (W, W1):
        rows, vals, locks = _week_inputs(f, [], t)
        tot, asg = LU.optimal_points(rows, f.cfg, vals, locks)
        for s, k in sorted(asg.items()):
            # a slot is a hole when nobody on the roster scores in it: empty, or held by a
            # player with NO GAME this week or tagged OUT (10-06: Butker on bye still
            # 'filled' the K slot). A zero projection with a game is not a hole.
            if k is not None:
                if (vals.get(k) or 0) > 0: continue
                if t == W:                                                 # this week: no game yet / OUT only
                    kf = f.mine.get(k)
                    if kf is None or not (getattr(kf, 'kick', None) is None or kf.designation in RU.UNUSABLE): continue
            if k is not None and k in locks: continue                     # a locked starter keeps his slot
            acc = set()
            for fm, sl in f.cfg.fam_slots.items():
                if s in sl: acc.add(fm)
            fams = sorted(acc)
            why = _hole_why(f, s, t)
            for c in f.best_fa(None, t, n=8, accept=fams):                 # deep enough that single-source (G5) kickers do not hide the cover (10-06: Santos)
                if t == W and (c.kicked or c.on_waivers): continue
                _merge(cands, c.key, c, dict(src='hole', hole=True, firm=True, slot=s, week=t,
                                             text=f'week-{t} hole at {s} ({why}); {c.name} {f.value(c, t):.1f} is the best free {c.fam} on week-{t} values'))
    # 4. DEF/K streams for W+1 (the objective decides whether the edge pays)
    for fam in ('DEF', 'K'):
        mine_best = max([f.value(f.mine[k], W1) or 0 for k in f.mine_keys if f.mine[k].fam == fam and f.mine[k].slot != 'IR'] or [0.0])
        for c in f.best_fa(fam, W1, n=2):
            if (f.value(c, W1) or 0) > mine_best:
                _merge(cands, c.key, c, dict(src='stream', week=W1,
                                             text=f'week-{W1} {fam} stream: {c.name} {f.value(c, W1):.1f} vs your best {mine_best:.1f} ({c.w1_src})'))
    # 5. next man up (a starter OUT now whose backup is a free agent)
    for a in ev.get('nextup') or []:
        if not a.get('fa'): continue
        k = a['fa']['key']
        r = a['row']
        _merge(cands, k, f.fa(k), dict(src='nextup', firm=True,
                                       text=f"next man up: {r['player']} ({r['slot']}) is {r['status']} — {a['fa']['name']} inherits the role"))
    # 7. depth (10-18, Caleb: "a longer view is valid"): a free agent whose rest-of-season
    #    per-week value clears my weakest bench player at a position I can start him by
    #    DEPTH_MARGIN. The objective decides whether he ever starts (dS_rest) — this only
    #    puts him in front of it. A player hurt NOW with a real role (Rashee Rice, 10-18)
    #    is exactly what this finds and the weekly producers never do.
    weakest = {}
    for k in f.mine_keys:
        m = f.mine[k]
        if m.slot in ('BN',) and m.fam in ('QB', 'RB', 'WR', 'TE') and m.designation not in RU.UNUSABLE:
            v = m.ros_pw or 0.0
            if m.fam not in weakest or v < weakest[m.fam][0]: weakest[m.fam] = (v, m.name)
    floor_any = min([v for v, _ in weakest.values()] or [0.0])
    for fam in ('QB', 'RB', 'WR', 'TE'):
        if fam == 'QB' and f.league != 'HH': continue                    # a 1-QB league never stashes a QB
        ref = min(weakest.get(fam, (floor_any, ''))[0], floor_any) if fam != 'QB' else weakest.get('QB', (floor_any, ''))[0]
        for c in f.best_fa(fam, 'rest', n=3) if hasattr(f, 'best_fa') else []:
            v = c.ros_pw or 0.0
            if v - ref < DEPTH_MARGIN: continue
            _merge(cands, c.key, c, dict(src='depth', text=f'depth: {c.name} {v:.1f}/wk rest-of-season vs your weakest bench {fam if fam in weakest else "player"} {ref:.1f} ({c.ros_src})'))
    # 6. registry add_yes
    for k, v in sorted((f.add_yes or {}).items()):
        if k.startswith('_') or k in f.state.roster_keys: continue
        _merge(cands, k, f.fa(k), dict(src='registry', text=f"registry add_yes (priority {v.get('priority', '?')}): {str(v.get('why', ''))[:90]}"))
    return [cands[k] for k in sorted(cands)]


def _hole_why(f, s, t):
    acc = f.cfg.accepts[s]
    who = [f.mine[k] for k in f.mine_keys if f.mine[k].slot != 'IR' and (f.mine[k].elig & acc)]
    if not who: return 'nobody on the roster is eligible'
    if all((f.value(x, t) or 0) > 0 for x in who): return 'every eligible player is needed in another slot'
    parts = []
    for x in who[:3]:
        v = f.value(x, t)
        if x.tm in f.byes.get(t, set()) or (t == f.week and getattr(x, 'kick', None) is None and x.designation not in RU.UNUSABLE):
            parts.append(f'{x.name} on bye')
        elif v is None or x.designation in RU.UNUSABLE: parts.append(f'{x.name} {x.designation}')
        elif v <= 0: parts.append(f'{x.name} {x.w1_src if t == f.week + 1 else "0"}')
    return ', '.join(parts) or 'no eligible player with a number'


# ================================================================== objective
def _week_inputs(f, changes, t):
    """Roster rows, values and locks for week t after `changes`
    [(add_fact|None, drop_fact|None, eff)] — the pure input to lineup.optimal_points."""
    W = f.week
    gone, added = set(), []
    for add, drop, eff in changes:
        if t == W and eff != 'W': continue
        if drop is not None: gone.add(drop.key)
        if add is not None: added.append(add)
    rows, vals, locks = [], {}, {}
    for k in f.mine_keys:
        d = f.mine[k]
        if d.slot == 'IR' or k in gone: continue
        rows.append(dict(key=k, elig=d.elig))
        vals[k] = f.value(d, t)
        if t == W and (d.locked or d.final or d.live):
            locks[k] = d.slot if d.slot not in ('BN', 'IR') else 'BN'
    for a in added:
        rows.append(dict(key=a.key, elig=a.elig))
        if t == W:
            ow = a.on_waivers
            late = bool(ow) and not (a.kick and ow['until'] < a.kick)      # still on waivers at his kickoff
            vals[a.key] = None if (a.kicked or late) else a.pts_w
        else:
            vals[a.key] = f.value(a, t)
    # a kicker or defense is fungible (the doctrine behind every stream call): cutting
    # one does not leave the slot empty in later weeks, it leaves the best free one, so
    # weeks after W value the cut DEF/K at the stream the engine will make (10-23: the
    # Chiefs for Walker read as -18.7 next week — an empty DEF slot the week the Texans
    # sat — while the stream board already preferred the free Cowboys)
    # ...and the stream RESTORES the slot, it never upgrades it: the phantom body is worth
    # at most what the cut man was worth that week (11-10: a free Eagles unit at a higher
    # PRESEASON number made cutting the Vikings — first in the league on the field — read
    # as a gain in every later week; a better free DEF is its own add, priced on its own)
    if t != W:
        for add, drop, eff in changes:
            if drop is None or drop.fam not in ('DEF', 'K') or drop.key not in gone: continue
            repl = _stream_value(f, drop.fam, t)
            if repl is None: continue
            own = f.value(drop, t)
            if own is not None: repl = min(repl, own)
            if repl <= 0: continue
            rk = f'__stream:{drop.fam}:{t}'
            if rk in vals: continue
            rows.append(dict(key=rk, elig=drop.elig)); vals[rk] = repl
    rows.sort(key=lambda r: r['key'])
    return rows, vals, locks


def _stream_value(f, fam, t):
    """The best free DEF/K's value in week t (W+1 or a rest week), or None."""
    if not hasattr(f, 'best_fa'): return None
    cache = f.__dict__.setdefault('_stream_cache', {})
    key = (fam, t if t == f.week + 1 else 'rest')
    if key not in cache:
        best = f.best_fa(fam, 'rest' if key[1] == 'rest' else t, n=1)
        cache[key] = (f.value(best[0], t) if best else None)
    v = cache[key]
    return (v if v is None or v > 0 else None)


class Objective:
    def __init__(self, facts, mech=None):
        self.f = facts
        self.mech = mech
        self.cache = {}
        teams = {facts.mine[k].tm for k in facts.mine_keys}
        self.teams = teams

    def _S(self, changes, t, extra_teams=()):
        f = self.f
        ck = tuple(sorted((a.key if a else '', d.key if d else '', e) for a, d, e in changes))
        if t in (f.week, f.week + 1):
            sig = ('t', t)
        else:
            rel = self.teams | set(extra_teams)
            sig = ('r', frozenset(f.byes.get(t, set()) & rel))
        key = (ck, sig)
        if key not in self.cache:
            rows, vals, locks = _week_inputs(f, changes, t)
            tot, asg = LU.optimal_points(rows, f.cfg, vals, locks)
            self.cache[key] = (tot, asg)
        return self.cache[key]

    def boom(self, changes):
        f = self.f
        rows, vals, locks = _week_inputs(f, changes, f.week + 1)
        _, asg = self._S(changes, f.week + 1)
        starting = {k for k in asg.values() if k}
        facts = {r['key']: (f.mine.get(r['key']) or next((a for a, _, _ in changes if a is not None and a.key == r['key']), None)) for r in rows}
        tot = 0.0
        for k, x in facts.items():
            if k in starting or x is None: continue
            tot += (x.boom or 0.0) * (x.ros_pw or 0.0)
        return tot

    def one_qb(self):
        f = self.f
        return sum(1 for sl in f.cfg.slots if 'QB' in f.cfg.accepts[sl]) == 1

    def insurance(self, changes):
        """QB2 insurance credit for the changes (see INS_*): > 0 only when the league starts
        one QB, the roster carries exactly one, and the changes add a QB without dropping one."""
        f = self.f
        if not self.one_qb(): return 0.0
        adds = [a for a, d, _ in changes if a is not None and a.fam == 'QB']
        if not adds or any(d is not None and d.fam == 'QB' for _, d, _ in changes): return 0.0
        if sum(1 for k in f.mine_keys if f.mine[k].fam == 'QB' and f.mine[k].slot != 'IR') != 1: return 0.0
        a = adds[0]
        if '_ins_repl' not in self.__dict__:
            best = [c for c in (f.best_fa('QB', 'rest', n=3) if hasattr(f, 'best_fa') else []) if c.key != a.key]
            self._ins_repl = (best[0].ros_pw or 0.0) if best else 0.0
        tot = 0.0
        for t in [f.week + 1] + list(f.rest_weeks or []):
            v = f.value(a, t) or 0.0
            if v <= 0: continue                                   # his own bye / not playing: no insurance that week
            repl = self._ins_repl * (INS_DEC_REPL if t >= INS_DEC_WEEK else 1.0)
            tot += INS_P_MISS * max(0.0, v - repl)
        return tot

    def week_weights(self):
        """{week: weight} for the playoff-first objective, or None while the team is not clinched
        (or the run did not say whether there is a bye — tests of the older objective)."""
        f = self.f
        q = float(getattr(f, 'p_playoffs', 0.0) or 0.0)
        pb = getattr(f, 'p_bye', None)
        if q < CLINCH_P or pb is None: return None
        pb = float(pb); first = PLAYOFF_WEEKS[0]
        if f.week <= first:
            r = {first: 1.0 - pb}
            nxt = pb + (1.0 - pb) * P_ADVANCE
        else:
            r = {}; nxt = 1.0                                              # alive in a later round: this week is certain
        for t in PLAYOFF_WEEKS[1:]:
            if t < f.week: continue
            if t == f.week: r[t] = 1.0; nxt = P_ADVANCE; continue
            r[t] = nxt; nxt *= P_ADVANCE
        lev = getattr(f, 'bye_leverage', None)
        seed_w = max(SEED_FLOOR, min(1.0, SEED_K * abs(float(lev)))) if lev is not None else SEED_FLOOR
        out = {}
        for t in [f.week, f.week + 1] + list(f.rest_weeks or []):
            if t > PLAYOFF_WEEKS[-1]: continue
            out[t] = round(W_ROUND * r.get(t, 0.0), 3) if t in PLAYOFF_WEEKS else round(seed_w, 3)
        return out

    def terms(self, changes, costs):
        """J and its terms for a set of changes against the current roster."""
        f = self.f
        W, W1 = f.week, f.week + 1
        xt = {a.tm for a, _, _ in changes if a is not None}
        dW = self._S(changes, W)[0] - self._S([], W)[0]
        dW1 = self._S(changes, W1)[0] - self._S([], W1)[0]
        rest = [self._S(changes, t, xt)[0] - self._S([], t, xt)[0] for t in f.rest_weeks]
        dR = (sum(rest) / len(rest)) if rest else 0.0
        # the playoff weeks, weighted by how likely the team is to be playing in them
        # (the sim's P(playoffs)); a locked-in team is judged on December strength
        play = [r for t, r in zip(f.rest_weeks, rest) if t in PLAYOFF_WEEKS]
        dP = (sum(play) / len(play)) if play else 0.0
        q = float(getattr(f, 'p_playoffs', 0.0) or 0.0)
        dB = self.boom(changes) - self.boom([])
        dIns = self.insurance(changes)
        # a bench player cut is depth lost: his rest-of-season per-week value never shows in
        # the optimal-lineup terms (he was not starting), so it is charged here (10-18)
        # 'bench' means not a starter on the baseline W+1 lineup — a starter displaced by a
        # lineup call this week (Curl behind Cross, 10-28) is depth too, whatever slot he
        # holds on Yahoo today; a W+1 starter's loss is already in the lineup terms
        base_tot, base_asg = self._S([], W1)
        base_start = {k for k in base_asg.values() if k}
        def _is_depth(d):
            if d.key not in base_start: return True
            # a W+1 'starter' whose removal costs the lineup nothing was a tie with the bench
            # (11-10: three 3.5-pt RBs; the one the optimizer happened to seat read as free
            # to cut while the 1.5-pt dead body was charged) — he is depth like the others
            return self._S([(None, d, 'W')], W1)[0] >= base_tot - 1e-9
        one_qb = self.one_qb()
        def _depth_loss(a, d):
            if d.fam in ('DEF', 'K'):                                      # a spare DEF/K is depth only above the best free one
                return max(0.0, (d.ros_pw or 0.0) - (_stream_value(f, d.fam, f.rest_weeks[0] if f.rest_weeks else W1) or 0.0))
            if one_qb and d.fam == 'QB' and a.fam == 'QB':                 # QB2 for QB2: the bench QB is replaced, not lost (11-18)
                return max(0.0, (d.ros_pw or 0.0) - (a.ros_pw or 0.0))
            if a.fam == d.fam:                                             # like for like: the depth lost is net of the man who takes his place (11-21)
                return max(0.0, (d.ros_pw or 0.0) - (a.ros_pw or 0.0))
            return d.ros_pw or 0.0
        dDepth = -sum(_depth_loss(a, d) for a, d, _ in changes if a is not None and d is not None and _is_depth(d))
        acq = costs.get('acq', 0); bid = costs.get('bid', 0) or 0; txn = costs.get('txn', 0)
        pen_fab = self.mech.fab_cost(bid) if getattr(self, 'mech', None) is not None else K_FAB * bid
        pen_acq = K_ACQ.get(f.league, 0.0) * acq * RU.acq_price(f.now, getattr(f, 'acq_left', None))
        ww = self.week_weights()
        by_week = None
        if ww is not None:
            dmap = {W: dW, W1: dW1}
            dmap.update({t: r for t, r in zip(f.rest_weeks, rest)})
            by_week = [(t, ww[t], round(dmap.get(t, 0.0), 3)) for t in sorted(ww)]
            J = (sum(w * d for _, w, d in by_week) + W_BOOM * dB + K_DEPTH * dDepth + dIns
                 - pen_acq - pen_fab - K_CHURN * txn)
        else:
            J = (W_NOW * dW + W_NEXT * dW1 + W_REST * dR + W_PLAY * q * dP + W_BOOM * dB + K_DEPTH * dDepth + dIns
                 - pen_acq - pen_fab - K_CHURN * txn)
        return dict(J=round(J, 3), by_week=by_week, dS_W=round(dW, 3), dS_W1=round(dW1, 3), dS_rest=round(dR, 3), dS_play=round(dP, 3), p_playoffs=round(q, 2),
                    d_boom=round(dB, 3), d_depth=round(dDepth, 3), d_ins=round(dIns, 3),
                    acq=acq, bid=bid, txn=txn,
                    pen_acq=round(pen_acq, 3), pen_fab=round(pen_fab, 3), pen_churn=round(K_CHURN * txn, 3),
                    rest_weeks=f'{f.rest_weeks[0]}-{f.rest_weeks[-1]}' if f.rest_weeks else '')


def fmt_terms(t):
    if t.get('by_week'):
        head = (f"J {t['J']:+.2f} = playoff-first: " + ' + '.join(f"{w:.2f}x{d:+.2f} (wk {wk})" for wk, w, d in t['by_week']))
    else:
        head = (f"J {t['J']:+.2f} = {W_NOW:.1f}x{t['dS_W']:+.2f} (wk W) + {W_NEXT:.1f}x{t['dS_W1']:+.2f} (W+1) + {W_REST:.1f}x{t['dS_rest']:+.2f} (rest, mean of wks {t['rest_weeks']})"
                + (f" + {W_PLAY * t.get('p_playoffs', 0):.2f}x{t.get('dS_play', 0.0):+.2f} (wks 15-17, P(playoffs) {t.get('p_playoffs', 0):.0%})" if t.get('p_playoffs') else ''))
    return (head
            + f" + 0.1x{t['d_boom']:+.2f} (bench boom) + {K_DEPTH:.1f}x{t.get('d_depth', 0.0):+.2f} (depth)" + (f" + {t['d_ins']:+.2f} (QB2 insurance)" if t.get('d_ins') else '') + f" - {t['pen_acq']:.2f} acq - {t['pen_fab']:.2f} FAB(${t['bid'] or 0}) - {t['pen_churn']:.2f} churn")


# ================================================================== feasibility
def candidate_block(f, c, ev):
    """Rules that bind regardless of the spot -> reason or None."""
    x = c.fact
    if x is None:
        r = next((r for r in c.reasons if r['src'] == 'breakout'), None)
        return 'not in the projection pool — usage only, no source prices him' if r and not r.get('in_pool') else 'not in this league\'s pool (owned, or no source prices him)'
    if x.owner is not None or x.key in f.state.roster_keys: return f'G1: on a roster in this league'
    if x.designation in RU.UNUSABLE: return f'G2: {x.designation} — {x.designation_src}'      # 10-13: Achane (torn ACL) off a preseason number
    # a person verified him out for the season (registry stash verdict): never an add, whatever
    # the pulse or the rival-drop window says (11-01: McLaurin resurfaced 8 days after the drop)
    sv_ = (getattr(f, 'stash_verdicts', {}) or {}).get(x.key) or {}
    if sv_.get('verdict') == 'season':
        return f"G2: out for the season — verified {sv_.get('as_of', '')}: {str(sv_.get('why', ''))[:90]}"
    if sv_.get('verdict') == 'skip':
        return f"registry: not a role — verified {sv_.get('as_of', '')}: {str(sv_.get('why', ''))[:90]}"
    if x.registry.add_no: return 'G11: registry add_no / unavailable'
    # a rival's drop of a real role is a fact the feeds may not carry yet (10-25: McLaurin,
    # season-ending knee on Monday night, dropped Saturday, team on bye -> the pulse read
    # him alive and the planner priced a $1 claim). Verify why; the registry add_yes clears it.
    rd = getattr(x, 'rival_drop', None)
    sv = x.season if isinstance(x.season, (int, float)) else ((x.season or {}).get('pts') if isinstance(x.season, dict) else None)
    if rd and (sv or 0) >= RIVAL_DROP_MIN_SEASON and not x.registry.add_yes:
        return f'G15: dropped by {rd[0]} on {rd[1][:10]} — a manager let a {sv:.0f}-point role go after his last game; find out why before claiming (a verified role is a registry add_yes)'
    if x.recently_dropped:
        lg, d = x.recently_dropped if isinstance(x.recently_dropped, (tuple, list)) else (f.league, x.recently_dropped)
        return f'you dropped him in {lg} on {d} (<= 7 days, either league)'
    if x.final or x.live: return 'his game is final / live'
    # a breakout add who would sit behind everyone at a position with dedicated slots
    if c.srcs == {'breakout'} and c.tier in ('A', 'B'):
        same = [f.mine[k] for k in f.mine_keys if f.mine[k].slot != 'IR' and f.mine[k].fam == x.fam and f.mine[k].designation not in RU.UNUSABLE]
        dedicated = [s for s in f.cfg.fam_slots.get(x.fam, ()) if s not in ('W/R/T', 'W/R', 'Q/W/R/T')]
        nslots = len(dedicated) or len(f.cfg.fam_slots.get(x.fam, ()))
        weak = min([m.pts_w for m in same if m.pts_w is not None] or [None]) if same else None
        if len(same) >= nslots + 1 and x.pts_w is not None and weak is not None and x.pts_w < weak:
            return f'sits behind everyone: you carry {len(same)} {x.fam}s for {nslots} slot(s) and he projects {x.pts_w:.1f} under your weakest {weak:.1f}'
    g = c.get('gate')
    if g is not None and g.verdict == 'BLOCK':
        return 'gate: ' + '; '.join(f'{gg} {m}' for gg, s_, m in g.checks if s_ == 'BLOCK')[:160]
    return None


def pair_block(f, c, s, repl):
    """Rules for this (candidate, spot) -> reason or None. The candidate's own doctrine
    (breakout tiers) is checked before the spot's, so the binding reason names it."""
    x = c.fact
    # 'depth' on a rest-of-season number that is itself ONE week of usage ('usage says
    # starter') is the same one week, not a second source (11-10: Estime, one Saints game,
    # read 9.0/wk and the depth producer handed him DeMario Douglas, 11 a game on the field)
    one_week = 'usage says starter' in (x.ros_src or '') and x.usage_prev != 'start'
    only_bk = not (c.srcs - {'breakout'} - ({'depth'} if one_week else set()))
    if c.tier == 'B' and only_bk:
        # ...or a body at his own position who is below the free replacement and below the
        # add himself: 'a real player waits' protects real players (11-21: Zonovan Knight,
        # the week's best free RB at 6.9, refused Audric Estime's spot — 4.7 and falling
        # behind a returned Etienne — while Estime started at RB2)
        body = (s.kind == 'drop' and s.fact is not None and s.fact.fam == x.fam
                and (s.fact.ros_pw or 0.0) - repl.get(s.fact.fam, 0.0) <= 0.0
                and (s.fact.ros_pw or 0.0) <= (x.ros_pw or 0.0) and (s.fact.pts_w or 0.0) < (x.pts_w or 0.0))
        if not c.held and not (s.kind in ('open', 'ir') or s.tier == 0 or body):
            return 'Tier B on one week of usage: an open, IR or dead spot only — a real player waits for the second week'
        if c.held and s.kind == 'spare':
            return 'Tier B (unpriced) never takes the spare DEF — Tier A only'
        if c.held and s.kind == 'drop' and s.tier >= 3 and x.pts_w is not None and (s.fact.pts_w or 0) >= x.pts_w:
            return f'Tier B held, but {s.label} ({s.fact.pts_w or 0:.1f}) projects at or above him ({x.pts_w:.1f}) this week'
    if c.tier == 'A' and only_bk and s.kind == 'drop' and s.tier >= 3:
        dv = (s.fact.ros_pw or 0) - repl.get(s.fact.fam, 0.0)
        xv = (x.ros_pw or 0) - repl.get(x.fam, 0.0)
        if dv > xv:
            return f'{s.label} is worth more over replacement at his position ({dv:+.1f}/wk) than the add at his ({xv:+.1f}/wk)'
    if s.kind == 'spare' and s.fam == 'QB':
        if x.fam != 'QB':
            return f'{s.label} is the QB2 — insurance on the highest-scoring slot: a QB-for-QB swap only'
        return None                                                         # QB for QB: the objective prices it (net depth)
    if x.fam == 'QB' and getattr(f, 'spare_qb', None) and s.kind == 'drop' and s.fact is not None and s.fact.fam != 'QB' and s.tier >= 2:
        return (f'a third QB never costs a {s.fact.fam}: you carry two for one slot — the swap is for the QB2 '
                f'({f.mine[f.spare_qb].name}), not {s.label}')
    if s.kind == 'spare' and s.tier != 0:                                   # a THIRD unit (tier 0) is a dead spot: anyone may take it
        # a priority-1 registry add_yes is a role a PERSON verified — as strong as Tier A
        # (10-23: Quay Walker, every-down LB, the D flex; IDP never has a market, so the
        # breakout tiers cannot see him)
        verified = (getattr(x.registry, 'add_yes', None) == 1)
        # ...and a HOLE cover: an empty slot this week outranks a spare defense that is fungible
        # anyway (11-05: Watt's bye left DL empty while the spare Commanders sat on the bench)
        if not (c.tier == 'A' or verified or c.hole or (x.fam == s.fam and ({'stream', 'hole', 'upgrade'} & c.srcs))):
            return f'{s.label} is the spare {s.fam}: a spot for a Tier-A add or a same-family stream only (~1 pt/wk on its own, 09-24)'
    # a HOLE is the bye man's empty slot for one week: he is not the spot for his own cover
    # unless the cover is clearly the better player for the rest of the year (11-05: 'add
    # Mafe, drop T.J. Watt' for Watt's bye week; 'add Molden, drop DeJean' for DeJean's)
    if c.hole and s.kind == 'drop' and s.fact is not None and (s.fact.fam == x.fam or (s.fact.elig & x.elig)):   # Watt is LB-listed in the DL slot
        on_bye = s.fact.tm in f.byes.get(f.week, set()) or s.fact.tm in f.byes.get(f.week + 1, set())
        if on_bye and (x.ros_pw or 0.0) < (s.fact.ros_pw or 0.0) + HOLE_BYE_UPGRADE:
            return f'{s.label} is on bye — the hole is HIS slot for one week; the cover comes from a bench body, not from cutting him ({x.ros_pw or 0:.1f} vs {s.fact.ros_pw or 0:.1f}/wk rest-of-season)'
    if s.kind == 'swap' and x.fam != s.fam:
        return (f'{s.label} is your only {s.fam}: a one-for-one {s.fam} swap only' if (s.n_fam or 1) <= 1
                else f'{s.label} is not the spare {s.fam}: a one-for-one {s.fam} swap only')
    if s.kind == 'swap' and x.fam == s.fam and (s.n_fam or 1) >= 2:
        # two or more of the family: the stream's spot is the SPARE (the weakest). A better
        # unit may take another one-for-one only as a rest-of-season upgrade (11-10: the
        # Ravens, a week-10 matchup, named the Vikings — first in the league on the field)
        if (x.ros_pw or 0.0) < (s.fact.ros_pw or 0.0) + DK_SWAP_MARGIN:
            return (f'{s.label} is not the spare {s.fam} — a one-for-one for a better {s.fam} rest-of-season only '
                    f'({x.ros_pw or 0:.1f} vs {s.fact.ros_pw or 0:.1f}/wk; the stream\'s spot is the spare)')
    if x.fam in ('DEF', 'K') and not c.hole and s.kind == 'drop' and s.tier >= 3:
        # ...unless that bench player is replacement level or worse at his own position
        # (10-28, Caleb: dropped Pierre Strong, GB's third RB at 0.75/wk, for the week-8
        # Commanders and kept the 49ers for their week-9 matchup — the engine had named the
        # 49ers because this rule made the dead RB spot illegal. A 1-pt stream never costs
        # a REAL player; a body below the free agents at his position is not one.)
        dv = (s.fact.ros_pw or 0.0) - repl.get(s.fact.fam, 0.0) if s.fact is not None else 0.0
        if dv > HOLE_VOR_MAX:
            return f'a {x.fam} stream that is not a hole never costs a real bench player ({s.label}, {dv:+.1f}/wk over the free replacement at {s.fact.fam})'
    # a kicker or defense is fungible: it NEVER costs a skill player or an IDP, hole or
    # not — the spot is an open spot, the spare/only DEF-K (a one-for-one swap), or a
    # dead/registry spot (10-06: 'add Boswell, drop Travis Kelce' at J +11 because the
    # rest-of-season term made Kelce look cheap)
    if x.fam in ('DEF', 'K') and s.kind == 'drop' and s.fact is not None and s.fact.fam not in ('DEF', 'K') and s.tier >= 2:
        # ...except a HOLE (the slot is empty this week or next) filled from a bench spot
        # that is replacement level or worse at its own position (10-28: the Texans' bye
        # left HH's DEF slot empty, the only DEF was a hold, and the 5th DB sat on the
        # bench below the free agents at his position — 'no roster spot exists' was wrong)
        dv = (s.fact.ros_pw or 0.0) - repl.get(s.fact.fam, 0.0)
        if dv <= HOLE_VOR_MAX: return None                       # a replacement-level body, hole or stream (10-28)
        if c.hole:
            return f'a {x.fam} hole never costs a real player: {s.label} is {dv:+.1f}/wk over the free replacement at {s.fact.fam}'
        return f'a {x.fam} never costs a {s.fact.fam} ({s.label}, {dv:+.1f}/wk over the free replacement) — kickers and defenses swap one-for-one'
    return None


# ================================================================== solve
def _previous_pairs(f):
    """(add_key, spot_id) pairs on the last plan written for this league and week, or
    the pairs handed in by the test harness (f.prev_plan_pairs). Empty when none."""
    given = getattr(f, 'prev_plan_pairs', None)
    if given is not None: return set(given)
    try:
        import json, os
        from . import paths as _paths
        p = _paths.data('') + f'plan_{f.league}.json'
        if not os.path.exists(p): return set()
        d = json.load(open(p))
        if int(d.get('week') or 0) != int(f.week): return set()
        return {(m.get('add_key'), m.get('spot_id')) for m in d.get('moves', []) if m.get('kind') == 'add' and m.get('spot_id')}
    except Exception:
        return set()


def plan_facts(facts, ev=None):
    """The planner on prepared facts and evidence. Pure. -> Plan"""
    ev = ev or {}
    f = facts
    if ev.get('p_playoffs') is not None:
        f.p_playoffs = float(ev['p_playoffs'])
    if ev.get('p_bye') is not None:
        f.p_bye = float(ev['p_bye']); f.bye_leverage = ev.get('bye_leverage')
    mech = Mechanics(f)
    pool = SpotPool(f, mech)
    obj = Objective(f, mech)
    cands = produce(f, ev)
    prev_pairs = _previous_pairs(f)
    # replacement level per family (best free agent's rest-of-season per-week value)
    repl = {}
    for fam in sorted({c.fact.fam for c in cands if c.fact} | {s.fam for s in pool.spots if s.fam}):
        b = f.best_fa(fam, f.week + 2 if f.rest_weeks else f.week + 1, n=1)
        repl[fam] = (b[0].ros_pw or 0.0) if b else 0.0
    rejected = {}
    pairs = {}             # (cand key, spot id) -> eval
    for c in cands:
        if c.fact is not None:
            hz = 'weekly' if c.fact.fam in ('DEF', 'K') else 'season'
            usage = None
            if c.fact.usage_now and f.usage_week:
                usage = f'wk{f.usage_week} {c.fact.usage_now_rule}'
            # a DEF/K stream or hole cover is priced on next week's posted lines: that is
            # the 'vegas' family the old stream calls named (ff.build stream_calls)
            extra = ['vegas'] if (c.fact.fam in ('DEF', 'K') and ({'stream', 'hole'} & c.srcs) and f.posted_lines_next()) else []
            # a HOLE cover replaces a slot that scores nothing this week (bye / empty / OUT): the
            # downside of a single-source add is bounded at zero, so G5 is a WARN there — the
            # gate's own exception (11-05: Watt on bye in the HH DL slot, every free DL blocked
            # by G5 because IDP has one source, and the card said 'lineup optimal')
            c['gate'] = f.gate_add(c.fact, horizon=hz, usage=usage, extra_sources=extra, floor_is_zero=bool(c.hole))
        why = candidate_block(f, c, ev)
        if why:
            rejected[c.key] = dict(cand=c, reason=why, J=None); continue
        best = None
        for s in pool.spots:
            e = _eval_pair(f, mech, obj, c, s, repl)
            if e['feasible'] and (c.key, s.id) in prev_pairs:
                # the call Caleb has already seen: a near-tie never flips it (a published
                # plan is a decision in flight; two WR5s' values move with every pull)
                e['J'] = round(e['J'] + STICKY_J, 3); e['sticky'] = STICKY_J
            pairs[(c.key, s.id)] = e
            if best is None or (e['J'] if e['feasible'] else -BIG) > (best['J'] if best['feasible'] else -BIG) \
                    or (not best['feasible'] and not e['feasible'] and e['J'] > best['J']):
                best = e
        c['best'] = best
    live = [c for c in cands if c.key not in rejected]
    # ---- assignment with a no-move column per candidate; budgets enforced by removal;
    #      then the joint re-evaluation (each move on its marginal value given the others).
    #      A move the joint pass removes frees its spot, so the assignment is re-solved
    #      without that candidate until the set is stable (11-10: Dicker, a second K cover,
    #      was handed the spare DEF over Estime, then died jointly next to Zvada — and the
    #      spot stayed empty: Estime read 'went to another move' that never shipped)
    excluded = set()
    while True:
        while True:
            rows_ = [c for c in live if c.key not in excluded]
            chosen = _assign(rows_, pool.spots, pairs)
            over = _budget_violation(f, mech, chosen, pairs)
            if not over: break
            ck, why = over
            excluded.add(ck)
            rejected[ck] = dict(cand=next(c for c in live if c.key == ck), reason=why, J=pairs[(ck, chosen[ck])]['J'])
        sel = dict(chosen)
        removed = False
        while sel:
            marg = _marginals(f, obj, sel, pairs, live)
            worst = min(sel, key=lambda k: (marg[k]['J'], k))
            if marg[worst]['J'] >= SHIP_J: break
            rejected[worst] = dict(cand=next(c for c in live if c.key == worst),
                                   reason=f"jointly with the rest of the plan it adds only J {marg[worst]['J']:+.2f} (< {SHIP_J}) — {fmt_terms(marg[worst])}",
                                   J=marg[worst]['J'])
            del sel[worst]; excluded.add(worst); removed = True
        if not removed: break
    marg = _marginals(f, obj, sel, pairs, live) if sel else {}
    # ---- the moves, in a deterministic order (by spot timing then J)
    moves = []
    for ck in sorted(sel, key=lambda k: (-marg[k]['J'], k)):
        c = next(x for x in live if x.key == ck)
        e = pairs[(ck, sel[ck])]
        s = pool.by_id(sel[ck])
        pool.take(s.id, c.name)
        moves.append(_add_move(f, c, s, e, marg[ck]))
    # ---- IR moves: verified season-ending, tag-eligible, free slot — ship whether or not an add uses the spot
    for s in pool.spots:
        if s.kind != 'ir' or s.id in pool.taken: continue
        pool.take(s.id, f'IR move {s.fact.name}')
        moves.append(_ir_move(f, mech, s.fact, firm=True))
    for im in pool.ir_moves:
        if im['status'] == 'ask':
            moves.append(_ir_move(f, mech, im['fact'], firm=False))
    # ---- unassigned candidates: the binding reason
    for c in live:
        if c.key in sel or c.key in rejected: continue
        b = c.best
        if b is None:
            rejected[c.key] = dict(cand=c, reason='no roster spot exists', J=None)
        elif not b['feasible']:
            rejected[c.key] = dict(cand=c, reason=f"best spot {b['spot_label']}: {b['reason']}", J=b['J'])
        elif b['J'] < SHIP_J:
            rejected[c.key] = dict(cand=c, reason=f"J {b['J']:+.2f} < {SHIP_J} at its best spot ({b['spot_label']}) — {fmt_terms(b['terms'])}", J=b['J'], terms=b['terms'])
        else:
            who = next((m for m in moves if m.get('spot_id') == b['spot_id']), None)
            rejected[c.key] = dict(cand=c, reason=f"its best spot ({b['spot_label']}) went to {who['add_name'] if who else 'another move'} at higher value", J=b['J'])
    # ---- the week-W lineup on the post-move roster -> slot transactions
    lineup_after, lmoves = _lineup_after(f, moves, ev)
    moves += lmoves
    plan = Plan(league=f.league, week=f.week, made=C.iso(f.now), moves=moves, lineup_after=lineup_after,
                rejected=[dict(key=k, name=v['cand'].name, reason=v['reason'], J=v['J'],
                               reasons=[r['text'] for r in v['cand'].reasons]) for k, v in sorted(rejected.items())],
                mechanics=mech.as_list(), excluded=[dict(player=d.name, reason=w) for d, w in pool.excluded],
                spots=[dict(id=s.id, kind=s.kind, label=s.label, tier=s.tier, taken_by=pool.taken.get(s.id)) for s in pool.spots],
                budgets=dict(acq_used=f.acq_used, acq_left=f.acq_left, acq_reset=C.iso(f.acq_reset) if f.league == 'HH' else None,
                             acq_reset_verified=False if f.league == 'HH' else None, fab_left=f.fab_left,
                             ir_free=f.ir_free, open_spots=f.open_spots),
                weights=dict(W_NOW=W_NOW, W_NEXT=W_NEXT, W_REST=W_REST, W_PLAY=W_PLAY, p_playoffs=getattr(f, 'p_playoffs', None), K_DEPTH=K_DEPTH, W_BOOM=W_BOOM, K_ACQ=K_ACQ.get(f.league), K_FAB=K_FAB,
                             K_CHURN=K_CHURN, SHIP_J=SHIP_J, REST_NORM=REST_NORM),
                notes=list(f.notes))
    wp = ev.get('winprob')
    if wp is not None:
        try: plan.winprob = wp(lineup_after)
        except Exception as e: plan.winprob = dict(error=repr(e))
    return plan


def _eval_pair(f, mech, obj, c, s, repl):
    x = c.fact
    base = dict(cand=c.key, spot_id=s.id, spot_label=s.label, feasible=False, reason=None, J=-BIG, terms=None, timing=None)
    why = pair_block(f, c, s, repl)
    d = s.fact
    rel = mech.release(d)
    options = []
    if rel['ok_now']:
        a = mech.acquire(x, c.tier, cand=c)
        options.append(('earliest', a))
        if d is not None and (f.value(d, f.week) or 0) > 0 and a['eff'] == 'W':
            options.append(('deferred', mech.deferred(x, c.tier)))
    else:
        options.append(('deferred', mech.deferred(x, c.tier)))
    best = None
    for how, a in options:
        # the drop must not lock before the add can happen
        if how == 'earliest' and a.get('at') and rel.get('lock_at') and rel['lock_at'] <= a['at']:
            a = mech.deferred(x, c.tier); how = 'deferred'
        eff = a['eff']
        ch = [(x, d, eff)]
        # an IR move of a verified season-ending player ships whether or not an add
        # uses its spot, so its transaction is not charged to the add
        txn = 1
        costs = dict(acq=1, bid=(a.get('bid') or 0) if f.league == 'BSB' and a['kind'] == 'claim' else 0, txn=txn)
        t = obj.terms(ch, costs)
        timing = _timing(f, x, d, a, rel, how, s)
        cand = dict(base, terms=t, J=t['J'], timing=timing, acquire=a, how=how, eff=eff)
        if f.league == 'BSB' and a['kind'] == 'claim' and f.fab_left is not None and (a.get('bid') or 0) > f.fab_left:
            cand['reason'] = f"bid ${a['bid']} exceeds the FAB left (${f.fab_left})"
        if best is None or cand['J'] > best['J']: best = cand
    if why:
        best['reason'] = why
    best['feasible'] = best.get('reason') is None
    return best


def _next_tue(f):
    """'Tuesday Dec 8, after this week's games' — the day a held-through-this-week move is made.
    The bare 'Tuesday (week-lock)' read as TODAY on a Tuesday card (12-01: the week-14 kicker
    cover printed 'Tuesday' on Tuesday of week 13, a week before it is due)."""
    d = f.week_start_next
    try: return f"Tuesday {d.strftime('%b')} {d.day}, after this week's games"
    except Exception: return "Tuesday, after this week's games"


def _timing(f, x, d, a, rel, how, s):
    now = f.now
    if how == 'deferred':
        lab = a['label'] if f.league == 'BSB' else _next_tue(f)
        return dict(label=lab, at=C.iso(a['at']) if a.get('at') else None,
                    deadline=C.iso(a['deadline']) if a.get('deadline') else None,
                    why=(rel.get('why') or 'held through this week: he plays for you first, the swap is after the week rolls'))
    if a['kind'] == 'claim':
        return dict(label=a['label'], at=C.iso(a['at']), deadline=C.iso(a['deadline']) if a.get('deadline') else None, why=a['why'])
    if a['kind'] == 'after_game':
        return dict(label='after game', at=C.iso(a['at']), deadline=None, why=a['why'])
    ks = [k for k in ((x.kick if (x.kick and x.kick > now) else None), rel.get('lock_at')) if k]
    if f.league == 'HH' and x.kick and x.kick > now and (f.value(x, f.week) or 0) <= 0:
        ks = [k for k in (rel.get('lock_at'),) if k]
    if ks:
        k0 = min(ks)
        return dict(label=f'before kickoff {C.stamp(k0)}', at=None, deadline=C.iso(k0), why=a['why'])
    return dict(label='now', at=None, deadline=None, why=a['why'])


def _assign(rows_, spots, pairs):
    """Hungarian over candidates x (spots + one no-move column each). Only pairs with
    J >= SHIP_J may be chosen. -> {cand key: spot id}"""
    if not rows_ or not spots: return {}
    n, m = len(rows_), len(spots)
    Cm = np.full((n, m + n), BIG)
    for i, c in enumerate(rows_):
        Cm[i, m + i] = 0.0
        for j, s in enumerate(spots):
            e = pairs.get((c.key, s.id))
            if e and e['feasible'] and e['J'] >= SHIP_J:
                # tie-break only (1e-3 per spot tier): on equal value an open / IR / dead
                # spot is used before a real player is cut, and a move made NOW takes the
                # open spot before a claim that only processes after the week rolls
                Cm[i, j] = -e['J'] + 1e-3 * (s.tier + 1) * (1.0 if e.get('eff') == 'W' else 0.5) \
                    + 1e-5 * ((s.fact.ros_pw or 0.0) if s.fact is not None else 0.0)      # equal J: the cheaper man is the spot
    ri, ci = linear_sum_assignment(Cm)
    out = {}
    for i, j in zip(ri, ci):
        if j < m and Cm[i, j] < BIG / 2: out[rows_[i].key] = spots[j].id
    return out


def _budget_violation(f, mech, chosen, pairs):
    """-> (cand key to drop, reason) or None. HH: adds effective this week <= acquisitions
    left; adds after the week rolls <= the cap. BSB: bids <= FAB left."""
    if not chosen: return None
    if f.league == 'HH' and f.acq_left is not None:
        now_ = [k for k, s in chosen.items() if pairs[(k, s)]['eff'] == 'W']
        nxt = [k for k, s in chosen.items() if pairs[(k, s)]['eff'] == 'W+1']
        if len(now_) > f.acq_left:
            k = min(now_, key=lambda k: (pairs[(k, chosen[k])]['J'], k))
            return k, f'HH acquisition cap: {f.acq_used} of {f.acq_cap} used since {C.stamp(f.acq_reset)} (reset day UNVERIFIED), {f.acq_left} left — higher-value adds take them'
        if len(nxt) > (f.acq_cap or 7):
            k = min(nxt, key=lambda k: (pairs[(k, chosen[k])]['J'], k))
            return k, f'HH acquisition cap for next week ({f.acq_cap})'
    if f.league == 'BSB' and f.fab_left is not None:
        tot = sum((pairs[(k, s)]['acquire'].get('bid') or 0) for k, s in chosen.items() if pairs[(k, s)]['acquire']['kind'] == 'claim')
        if tot > f.fab_left:
            ks = [k for k, s in chosen.items() if pairs[(k, s)]['acquire']['kind'] == 'claim']
            k = min(ks, key=lambda k: (pairs[(k, chosen[k])]['J'], k))
            return k, f'FAB budget: the plan\'s bids total ${tot}, ${f.fab_left} left'
    return None


def _marginals(f, obj, sel, pairs, live):
    """Each selected move's value given all the others (leave-one-out on the joint set)."""
    byk = {c.key: c for c in live}
    def chg(keys):
        out, costs = [], dict(acq=0, bid=0, txn=0)
        for k in keys:
            e = pairs[(k, sel[k])]
            c = byk[k]
            sid = sel[k]
            spot_fact = f.mine.get(sid.split(':', 1)[1]) if ':' in sid else None
            out.append((c.fact, spot_fact, e['eff']))
            costs['acq'] += 1
            costs['txn'] += 1
            if f.league == 'BSB' and e['acquire']['kind'] == 'claim': costs['bid'] += e['acquire'].get('bid') or 0
        return out, costs
    keys = sorted(sel)
    allc, allcost = chg(keys)
    full = obj.terms(allc, allcost)
    res = {}
    for k in keys:
        rest = [x for x in keys if x != k]
        rc, rcost = chg(rest)
        part = obj.terms(rc, rcost)
        res[k] = {kk: (full[kk] if kk in ('p_playoffs', 'rest_weeks') else
                       round(full[kk] - part[kk], 3) if isinstance(full[kk], (int, float)) and not isinstance(full[kk], bool) else full[kk]) for kk in full}
        if full.get('by_week') and part.get('by_week'):                    # the per-week terms are marginal too
            pm = {t: d for t, _, d in part['by_week']}
            res[k]['by_week'] = [(t, w, round(d - pm.get(t, 0.0), 3)) for t, w, d in full['by_week']]
    return res


def _gate_dict(g):
    if g is None: return None
    return dict(verdict=g.verdict, checks=[dict(gate=a, status=b, msg=c) for a, b, c in g.checks if b != 'PASS'])


def _add_move(f, c, s, e, terms):
    x = c.fact
    d = s.fact
    txns = []
    if s.kind == 'ir':
        txns.append(dict(op='ir', player=d.name, key=d.key))
    a = e['acquire'] if e['how'] == 'earliest' else None
    if e['acquire']['kind'] == 'claim':
        txns.append(dict(op='claim', player=x.name, key=x.key, bid=e['acquire'].get('bid')))
    else:
        txns.append(dict(op='add', player=x.name, key=x.key))
    if d is not None and s.kind != 'ir':
        txns.append(dict(op='drop', player=d.name, key=d.key))
    # an add that passed every hard rule and J >= 3 is a decision, not a provisional
    # call; WARN checks ride on the tile as 'check first' (as today)
    firm = True
    reasons = [r['text'] for r in c.reasons]
    if s.kind == 'open': reasons.append('the spot: an open roster spot — no drop needed')
    elif s.kind == 'ir': reasons.append(f'the spot: {d.name} moves to IR ({d.registry.why[:80]}) — his spot takes the add')
    else:
        dwhy = (f'the third {s.fam} on the roster — the spare unit is a dead spot ({d.ros_pw or 0:.1f}/wk; {d.ros_src})' if (s.tier == 0 and s.kind == 'spare') else
                'dead spot — verified in the registry' if s.tier == 0 else
                (d.registry.call or 'registry drop_ok')[:80] if s.tier == 1 else
                (f'the QB2 — a QB-for-QB swap ({x.ros_pw or 0:.1f} vs {d.ros_pw or 0:.1f}/wk rest-of-season' + (f'; tagged {d.designation}' if d.designation in RU.TAGGED else '') + ')') if (s.kind == 'spare' and s.fam == 'QB') else
                (f'the spare {s.fam}' if s.kind == 'spare' else f'the only {s.fam}' if (s.n_fam or 1) <= 1 else f'a one-for-one {s.fam} upgrade ({x.ros_pw or 0:.1f} vs {d.ros_pw or 0:.1f}/wk rest-of-season)') if s.kind in ('spare', 'swap') else
                f'rest-of-season {d.ros_pw or 0:.1f}/wk ({d.ros_src})' + (f'; tagged {d.designation} — the tag is not counted' if d.designation in RU.TAGGED else ''))
        reasons.append(f'the spot: {d.name} — {dwhy}')
    return dict(id=f'{f.league}:{x.key}', league=f.league, kind='add', add_name=x.name, add_key=x.key, fam=x.fam, tm=x.tm,
                drop_name=(d.name if d is not None and s.kind != 'ir' else None), spot_id=s.id, spot_kind=s.kind, spot_label=s.label,
                txns=txns, value_terms=terms, J=terms['J'], when=e['timing']['label'], at=e['timing'].get('at'),
                deadline=e['timing'].get('deadline'), timing_why=e['timing'].get('why'), eff=e['eff'],
                gates=dict(add=_gate_dict(c.get('gate')), drop=_gate_dict(s.gate)), reasons=reasons,
                tier=c.tier, srcs=sorted(c.srcs), provisional=not firm,
                values=dict(add=dict(w=x.pts_w, w1=x.pts_w1, w1_src=x.w1_src, ros=x.ros_pw, ros_src=x.ros_src, boom=x.boom),
                            drop=(dict(w=d.pts_w, w1=d.pts_w1, ros=d.ros_pw, ros_src=d.ros_src) if d is not None else None)))


def _ir_move(f, mech, d, firm):
    rel = mech.release(d)
    when = rel['label'] if not rel['ok_now'] else ('now' if firm else 'ask first')
    why = (f"{d.name} ({d.designation}) — {d.registry.why[:110]}. IR, not drop: a free IR slot keeps him and frees the roster spot"
           if firm else f"{d.name} is tagged O: whether O is IR-eligible in this league is UNVERIFIED — ask / check the IR slot before relying on the spot")
    return dict(id=f'{f.league}:ir:{d.key}', league=f.league, kind='ir', add_name=None, add_key=None, fam=d.fam, tm=d.tm,
                drop_name=None, spot_id=f'ir:{d.key}', spot_kind='ir', spot_label=d.name,
                txns=[dict(op='ir', player=d.name, key=d.key)], value_terms=None, J=None, when=when,
                at=C.iso(rel['at']) if rel.get('at') else None, deadline=None, timing_why=rel.get('why'),
                eff='W' if rel['ok_now'] else 'W+1', gates=dict(add=None, drop=None), reasons=[why],
                tier=None, srcs=['ir'], provisional=not firm, ir_name=d.name, ir_slot=d.slot)


def _lineup_after(f, moves, ev):
    """Optimal week-W lineup on the post-move roster; changes vs the current slots
    become slot transactions (in the add's Move when he is the one who starts)."""
    W = f.week
    changes = []
    for m in moves:
        if m['kind'] == 'add' and m['eff'] == 'W':
            add = f.fa(m['add_key'])
            # the player who leaves the active roster: dropped, or moved to IR (10-06:
            # an IR'd starter stayed in the lineup pairing as 'bench Kam Curl')
            drop = f.mine.get(next((t['key'] for t in m['txns'] if t['op'] in ('drop', 'ir')), None) or '')
            changes.append((add, drop, 'W'))
        if m['kind'] == 'ir' and m['eff'] == 'W' and not m['provisional']:
            changes.append((None, f.mine.get(m['txns'][0]['key']), 'W'))
    rows, vals, locks = _week_inputs(f, changes, W)
    tot, asg = LU.optimal_points(rows, f.cfg, vals, locks)
    r0, v0, l0 = _week_inputs(f, [], W)
    cur_tot, _ = LU.optimal_points(r0, f.cfg, v0, l0)
    gone = {d.key for _, d, _ in changes if d is not None}
    # the dropped starter's slot stays mapped to him so the lineup pairing says
    # 'over Butker (dropped)' at K instead of borrowing an unrelated displaced
    # starter (10-06: 'start Mevis at K over Chiefs')
    cur = {f.mine[k].slot: k for k in f.mine_keys if f.mine[k].slot not in ('BN', 'IR')}
    gone_slots = {f.mine[k].slot: k for k in gone if k in f.mine and f.mine[k].slot not in ('BN', 'IR')}
    for sl in gone_slots: cur.pop(sl, None)
    cur_set, opt_set = set(cur.values()), {k for k in asg.values() if k}
    real_in, real_out = opt_set - cur_set, cur_set - opt_set
    fact = lambda k: f.mine.get(k) or f.fa(k)
    unclaimed = set(real_out)
    lmoves = []
    by_add = {m['add_key']: m for m in moves if m['kind'] == 'add'}
    # who each newcomer replaces: the optimizer permutes equivalent slots (RB1/RB2,
    # TE/W/R/T), so 'the man in that slot now' is often still a starter elsewhere.
    # Pair each incoming player with a displaced starter ELIGIBLE for the slot he
    # takes — most constrained slot first, same family preferred, then the slot's
    # current occupant, then the lowest value (10-13: 'Pierce at W/R/T over Vikings',
    # '49ers at DEF over LaPorta' — three bye starters handed out alphabetically).
    def _ok(k, s):
        x = fact(k)
        return bool(x is not None and (x.elig & f.cfg.accepts.get(s, set())))
    def _chain(s):
        # the starter the newcomer in slot s actually pushes out: follow the occupant of s
        # to wherever the optimizer moved him, until someone lands on the bench
        # (10-13: Pierce at RB2 pushes Lloyd to W/R/T, which pushes LaPorta out)
        k = cur.get(s); seen = set()
        while k is not None and k not in seen:
            if k in unclaimed: return k
            seen.add(k)
            s2 = next((z for z, kk in asg.items() if kk == k and z != s), None)
            if s2 is None: return None
            k = cur.get(s2)
        return None
    pairing = {}
    pending = [s for s in f.cfg.slots if asg.get(s) is not None and asg.get(s) in real_in and not gone_slots.get(s)]
    while pending:
        opts = {s: [k for k in unclaimed if _ok(k, s)] for s in pending}
        s = min(pending, key=lambda z: (len(opts[z]), f.cfg.slots.index(z)))
        o = asg[s]; of = fact(o); c_ = cur.get(s)
        ch = _chain(s)
        cand = ([ch] if ch else []) + [k for k in opts[s] if k != ch]
        if cand and ch:
            pairing[s] = ch; unclaimed.discard(ch)
        elif cand:
            cand.sort(key=lambda k: (0 if fact(k).fam == of.fam else 1, 0 if k == c_ else 1, vals.get(k) or 0.0, k))
            pairing[s] = cand[0]; unclaimed.discard(cand[0])
        else:
            pairing[s] = None
        pending.remove(s)
    for s in f.cfg.slots:
        o = asg.get(s); c_ = cur.get(s)
        if o is None or o not in real_in: continue
        dropped_here = gone_slots.get(s)
        if dropped_here:
            out = None; of, xf = fact(o), fact(dropped_here)
        else:
            out = pairing.get(s)
            of, xf = fact(o), (fact(out) if out else None)
        gain = (vals.get(o) or 0.0) - ((vals.get(out) or 0.0) if out else 0.0)
        bye_out = xf is not None and xf.designation not in RU.UNUSABLE and getattr(xf, 'kick', None) is None and not (vals.get(out or dropped_here) or 0)
        sit_out = xf is not None and (xf.designation in RU.UNUSABLE or bye_out)      # OUT or no game this week: a hole (10-06)
        hole = c_ is None and out is None
        q_zero = xf is not None and xf.designation in ('Q', 'D') and not (vals.get(out) or 0)
        prov_why = []
        if not (sit_out or hole):
            if gain < NOISE: prov_why.append(f'inside the {NOISE}-pt noise band')
            if not of.market_ready or (xf is not None and not xf.market_ready): prov_why.append('no player market posted yet for his game')
            if (of.line or {}).get('partial'): prov_why.append('thin market (TD price only)')
            if q_zero: prov_why.append(f'{xf.name} is {xf.designation} and projected 0.00 — the source assumes he is OUT')
            lr = ev.get('lineup_reason')
            if lr is not None:
                try:
                    r_ = lr(of.kick)
                    if r_: prov_why.append(f'inputs degraded ({r_})')
                except Exception: pass
        txns = [dict(op='start', player=of.name, key=o, slot=s)] + ([dict(op='bench', player=xf.name, key=out)] if (xf and out) else [])
        # the slot's holder merely slides elsewhere: name it (10-17: 'Strong at RB2 over Douglas')
        slide = ''
        if c_ and out and c_ != out:
            s2 = next((z for z, kk in asg.items() if kk == c_ and z != s), None)
            if s2: slide = f' ({fact(c_).name} slides to {s2})'
        if o in by_add:
            by_add[o]['txns'] += txns
            by_add[o]['lineup'] = dict(slot=s, over=(((xf.name + ' (dropped)') if dropped_here else xf.name) if xf else 'empty') + slide, gain=round(gain, 2))
            continue
        # the move must happen before EITHER man locks: a Sunday starter over a Thursday
        # sitter is a Thursday decision (11-11: 'Curl over Cross by Sun 4:05' while Cross,
        # WAS, locked Thursday night with the week's first game)
        kick = of.kick
        xk = getattr(xf, 'kick', None) if xf is not None else None
        if xk and xk > f.now and (not kick or xk < kick): kick = xk
        lmoves.append(dict(id=f'{f.league}:lineup:{s}', league=f.league, kind='lineup', add_name=None, add_key=None,
                           fam=of.fam, tm=of.tm, drop_name=None, spot_id=None, spot_kind=None, spot_label=None,
                           txns=txns, value_terms=dict(J=round(gain, 3), dS_W=round(gain, 3)), J=round(gain, 3),
                           when=(f'before kickoff {C.stamp(kick)}' if kick and kick > f.now else 'now'),
                           at=None, deadline=C.iso(kick) if kick else None, timing_why='', eff='W', gates=dict(add=None, drop=None),
                           reasons=[((f"{xf.name} has no game this week (bye) — the slot scores nothing until he is replaced" if bye_out else f"{xf.name} is {xf.designation} — the slot scores nothing until he is replaced") if sit_out else
                                     'the slot is empty' if hole else f'{gain:+.2f} this week') + slide] + prov_why,
                           tier=None, srcs=['lineup'], provisional=bool(prov_why), slot=s, start=of.name,
                           sit=(xf.name if xf else None), gain=round(gain, 2), phase=C.lineup_phase(kick) if kick else 'unknown'))
    after = dict(total=round(tot, 2), optimal_before_moves=round(cur_tot, 2),
                 slots={s: (fact(k).name if k else None) for s, k in asg.items()},
                 keys={s: k for s, k in asg.items()})
    return after, lmoves


# ================================================================== the plan
class Plan:
    def __init__(self, **kw):
        self.winprob = None
        self.__dict__.update(kw)

    def to_json(self):
        def clean(o):
            if isinstance(o, dict): return {str(k): clean(v) for k, v in o.items() if not str(k).startswith('_')}
            if isinstance(o, (list, tuple)): return [clean(v) for v in o]
            if isinstance(o, set): return sorted(clean(v) for v in o)
            if isinstance(o, (np.floating,)): return float(o)
            if isinstance(o, (np.integer,)): return int(o)
            if hasattr(o, 'isoformat'): return o.isoformat()
            return o
        d = {k: v for k, v in self.__dict__.items()}
        return json.dumps(clean(d), indent=1, sort_keys=True, default=str)

    def summary(self):
        L = [f'PLAN — {self.league} week {self.week} ({self.made}) — {sum(1 for m in self.moves if not m["provisional"])} firm move(s), '
             f'{sum(1 for m in self.moves if m["provisional"])} provisional, {len(self.rejected)} considered and rejected']
        for m in self.moves:
            L.append(f"  {'PROV' if m['provisional'] else 'MOVE'} [{m['kind']}] " + ' ; '.join(_txn_txt(t) for t in m['txns']) + f"   when: {m['when']}")
            if m.get('value_terms') and m['kind'] == 'add': L.append('       ' + fmt_terms(m['value_terms']))
            for r in m['reasons'][:4]: L.append(f'       - {r}')
        return '\n'.join(L)


def _txn_txt(t):
    op = t['op']
    if op == 'claim': return f"claim {t['player']} (${t.get('bid')})"
    if op == 'start': return f"start {t['player']} at {t['slot']}"
    if op == 'bench': return f"bench {t['player']}"
    if op == 'ir': return f"{t['player']} -> IR"
    return f"{op} {t['player']}"


def evidence_from_run(run, lg):
    R = run['leagues'][lg]
    ev = dict(breakout_rows=(R.get('breakout') or {}).get('rows', []),
              upgrades=R['wire'].upgrade_board(R['lineup']),
              nextup=(R.get('nextup') or {}).get('alerts', []))
    CR = run.get('contract')
    if CR is not None and hasattr(CR, 'lineup_reason'): ev['lineup_reason'] = CR.lineup_reason
    ev['winprob'] = lambda after: _winprob(run, lg, after)
    po = R.get('playoff') or {}
    try:
        ev['p_playoffs'] = float((po.get('p') or {}).get(R['state'].me, 0.0)) if po else None
    except Exception:
        ev['p_playoffs'] = None
    if po:
        ev['p_bye'] = float(po.get('mine_bye') or 0.0); ev['bye_leverage'] = po.get('bye_leverage')
    return ev


def _winprob(run, lg, after):
    """P(beat opponent) / P(beat median) on the FINAL lineup only."""
    R = run['leagues'][lg]
    w = R.get('win') or {}
    cur = {s: (r['key'] if r else None) for s, r in R['lineup']['current'].items()}
    if all(cur.get(s) == after['keys'].get(s) for s in R['state'].cfg.slots) and w.get('current'):
        c = w['current']
        return dict(p_opp=c.get('p_opp'), p_med=c.get('p_med'), mean=c.get('mean'), note='final lineup = current lineup (the engine\'s own number)')
    from . import winprob as WP
    rows = {r['key']: r for r in R['lineup']['rows']}
    P = run['proj']
    lu_rows = []
    for s, k in after['keys'].items():
        if not k: continue
        r = rows.get(k)
        if r is None:
            e = R['wire'].pool.get(k) or {}
            L = P.line(k, e.get('pos'), e.get('tm'))
            from . import score as SC
            r = dict(key=k, player=e.get('name', k), pos=e.get('pos'), tm=e.get('tm'), line=L, pts=SC.points(L, lg), designation='none')
        lu_rows.append(r)
    fake = dict(current={i: r for i, r in enumerate(lu_rows)}, optimal={i: r for i, r in enumerate(lu_rows)}, rows=[])
    res = WP.evaluate(R['state'], P, fake, lg, actuals=R.get('actuals'), fill=R.get('win_fill'))
    c = res['current']
    return dict(p_opp=c.get('p_opp'), p_med=c.get('p_med'), mean=c.get('mean'), note='sampled on the planner\'s final lineup')


def plan(run, lg):
    """Shadow entry point: facts from the run, evidence from the run, the plan. Pure."""
    f = Facts.build(run, lg)
    return plan_facts(f, evidence_from_run(run, lg))
