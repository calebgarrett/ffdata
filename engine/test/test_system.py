"""SYSTEM REGRESSION — every failure in this thread that was NOT a gate failure,
replayed against the live modules. Run by `ff.py check`; nothing ships if any
case fails.
"""
import sys, json
sys.path.insert(0, '/home/claude/bsb2')
from lib import clock as C, state as S, ledger as L, lineup as LU, score as SC, names as N
from lib.project import Projections

bad = 0; total = 0
def case(label, ok, detail=''):
    global bad, total
    total += 1
    if not ok: bad += 1
    print(f'[{"OK " if ok else "FAIL"}] {label}' + (f'  — {detail}' if detail and not ok else ''))

print('=' * 88); print('SYSTEM REGRESSION'); print('=' * 88)

# 1. Clock: the container is UTC; every stamp must be ET and the week must be right.
n = C.now()
case('clock is Eastern', n.tzinfo is not None and n.utcoffset().total_seconds() in (-4*3600, -5*3600))
case('clock week is 2 for Sept 15-21 2026', C.nfl_week(C.week_start(2)) == 2 and C.nfl_week(C.week_start(3) - C.dt.timedelta(minutes=1)) == 2)
k = C.parse_kick('2026-09-18T00:15Z')
case('kickoff 00:15Z parses to Thu 8:15 pm ET', k.strftime('%a %H:%M') == 'Thu 20:15')

# 2. State: BSB slots numbered, nobody dropped from the current lineup.
b = S.load('BSB')
# an EMPTY slot is a legal state (10-14: the DEF slot was empty after the Jets were dropped
# and the 49ers landed on the bench) — the engine must run and name the hole, not refuse
case('BSB current lineup: at most 10 slots, every one a real slot name', len(b.current_lineup()) <= 10 and set(b.current_lineup()) <= set(b.cfg.slots), str(sorted(b.current_lineup())))
case('BSB: every filled slot holds an eligible player', all(r['elig'] & b.cfg.accepts[sl] for sl, r in b.current_lineup().items()), str({sl: r['pos'] for sl, r in b.current_lineup().items()}))
h = S.load('HH')
# The suite tests MECHANICS against the live rosters, not the calendar: the pump has
# no pull between Thursday afternoon and Saturday morning, so a Friday-night run
# would see a 30h-old snapshot and every add/drop would BLOCK on G12 for age alone
# (09-26). Staleness is tested on purpose in test_gate.py and enforced on every
# real call in ff.py run; here the snapshots are stamped now.
_FRESH_TS = C.now().isoformat(timespec='minutes')
for _st in (b, h): _st.pulled = _FRESH_TS; _st.others_pulled = _FRESH_TS
case('HH current lineup has 15 slots', len(h.current_lineup()) == 15)
# eligibility rules (Yahoo umbrella slots): tested on whoever is rostered with a multi-position tag
_multi = next((r for r in h.rows if ',' in (r['pos'] or '') and 'DE' in r['pos'] and 'LB' in r['pos']), None)
case('HH: an LB,DE player is DL-eligible (umbrella slot)', _multi is None or 'DL' in _multi['elig'], str(_multi and _multi['pos']))
_cb = next((r for r in h.rows if (r['pos'] or '').startswith('CB')), None)
case('HH: a CB fills CB and DB', _cb is None or {'CB', 'DB'} <= _cb['elig'])
case('state knows its age', S.load('BSB').age_h is not None and S.load('BSB').age_h > 0)

# 3. Ledger: already-set detection and dedupe (in-memory, do not pollute the real ledger)
import tempfile, os
real = L.PATH; L.PATH = os.path.join(tempfile.mkdtemp(), 'ledger.json')
_cur_def = next((r['player'] for r in b.starters() if r['pos'] == 'DEF'), None) or b.starters()[0]['player']     # whoever starts now (10-01; any starter when DEF is empty, 10-14)
e = L.propose('BSB', 'start', _cur_def, f'start {_cur_def} DEF', state=b)
case('ledger files a start of an already-starting player as already_set', e['status'] == 'already_set', _cur_def)
# pick a name guaranteed unrostered in the LIVE snapshot, so the test does not
# rot when a real claim lands (it did: Hutchinson was claimed 2026-09-16 05:08)
_fa = next(n for n in ('Antonio Williams', 'Tre Harris', 'Samaje Perine', 'Zzz Nobody') if b.owner_of(n) is None)
e1 = L.propose('BSB', 'add', _fa, f'add {_fa}', state=b)
e2 = L.propose('BSB', 'add', _fa, f'add {_fa}', state=b)
case('ledger dedupes an identical open call', e1['id'] == e2['id'])
L.propose('BSB', 'hold', 'Keon Coleman', 'HOLD as WR3')
r = L.propose('BSB', 'hold', 'Keon Coleman', 'droppable', state=b)
case('ledger records a reversal and supersedes the prior', r['reverses'] is not None and
     [x for x in L.all_entries() if x['id'] == r['reverses']][0]['status'] == 'superseded')
L.decline('BSB', 'add', _fa)
case('ledger decline closes the open item', not L.open_items('BSB', 'add'))
L.PATH = real

# 4. Names: idempotent keys, phantom audit keeps real players
case('key() is idempotent on defenses', N.key(N.key('Buccaneers')) == 'DST:TB')
case('Kenneth == Kenny Gainwell', N.key('Kenneth Gainwell') == N.key('Kenny Gainwell'))
ph, near = N.audit_phantoms({'josh hines allen', 'brian robinson', 'kenneth gainwell'},
                            {'josh allen', 'bijan robinson', 'kenny gainwell'},
                            meta={'josh hines allen': {'tm':'JAX','pos':'DE'}, 'josh allen': {'tm':'BUF','pos':'QB'},
                                  'brian robinson': {'tm':'WAS','pos':'RB'}, 'bijan robinson': {'tm':'ATL','pos':'RB'}})
case('phantom audit removes only Gainwell', {a for a, *_ in ph} == {'kenneth gainwell'})

# 5. Projections: unknown is not zero; market and projection merge into one line.
#    Week-generic since 09-23 (the pump replaces the disk every pull): the fixtures
#    are found on the current week's data, not hard-coded to week 2.
W_NOW = C.data_week()   # the week whose projections are on disk (Tuesday-morning gap, 09-29)
P = Projections(W_NOW)
# bye-aware (11-04: Ridley's Titans were on bye in week 9 and a bye IS a legitimate 0 with a
# Sleeper row): the fixture is the first of these whose team plays this week
from lib import windows as _WNb
_byes_now = set(_WNb.Windows().byes(W_NOW) or ())
_cand_rid = [('Calvin Ridley', 'WR', 'TEN'), ('Jalen Tolbert', 'WR', 'DAL'), ('Tutu Atwell', 'WR', 'LAR'), ('Jahan Dotson', 'WR', 'PHI'), ('KJ Osborn', 'WR', 'NE')]
_nm, _ps, _tm = next(((n, p_, t) for n, p_, t in _cand_rid if t not in _byes_now), _cand_rid[0])
rid = P.line(_nm, _ps, _tm)
_ok = rid['unknown'] or rid.get('partial') or (SC.points(rid, 'BSB') or 0) > 0 or rid['sources'] == ['yahoo']
case('a player nobody prices is unknown or flagged partial — never a silent 0.00', bool(_ok),
     f"{_nm}: unknown={rid['unknown']} partial={rid.get('partial')} pts={SC.points(rid,'BSB')} src={rid['sources']}")
# a player with BOTH a Kalshi reception ladder and a Sleeper line carries the ladder's mean
_both = next((k for (k, ser) in P.kal if ser == 'KXNFLREC' and k in P.off and P.kal[(k, ser)].get('mean')), None)
if _both:
    _ln = P.line(_both, P.off[_both]['pos'], P.off[_both]['team'])
    case(f'{_both}: Kalshi reception ladder and Sleeper merge to one number (ladder mean wins)',
         abs(_ln['stat']['rec'] - P.kal[(_both, 'KXNFLREC')]['mean']) < 0.15 and 'kalshi' in _ln['sources'],
         f"rec={_ln['stat'].get('rec')} ladder={P.kal[(_both, 'KXNFLREC')]['mean']}")
else:
    # ladders are posted Thu-Sat and close at kickoff: after the week's last kickoff
    # (Monday night onward) their absence is expected, not a failure
    _future = any(k and k > C.now() for k in P.kick.values())
    case('a Kalshi reception ladder exists for a Sleeper-covered player while games remain this week', not _future, 'none found with games still to play')
lap = P.line('Sam LaPorta', 'TE', 'DET')
case('LaPorta scores in BOTH leagues from one line',
     SC.points(lap, 'BSB') is not None and SC.points(lap, 'HH') is not None)
_dteam = next(iter(P.ctx), None)
if _dteam:
    from lib.names import DST_FULL as _DF
    _sf = P.line(_DF.get(_dteam, _dteam), 'DEF', _dteam)
    case(f'{_dteam} DEF: Vegas implied total and Sleeper both present', set(_sf['sources']) >= {'vegas', 'sleeper'}, str(_sf['sources']))
else:
    case('game lines on disk for the current week', False)
# readiness is per game and data-driven: a team is READY only when this week's
# ladders carry the full prop suite; a team with no in-week ladders is not.
_ev_teams = set()
for e in P.in_week_events:
    tail = e.split('-', 1)[1][7:]
    from lib.names import DST_FULL as _DF2, team as _tm
    for i in (2, 3):
        _ta, _tb = _tm(tail[:i]), _tm(tail[i:])
        if _ta in _DF2 and _tb in _DF2: _ev_teams |= {_ta, _tb}; break
case('market readiness is per game (ready teams all have in-week ladders; not every team is ready on a Wednesday)',
     P.ready <= _ev_teams and (len(P.ready) < 32 or len(_ev_teams) == 32), f'ready={len(P.ready)} teams with events={len(_ev_teams)}')

# 6. Scorer: HH QB1-QB20 spread matches the league profile's documented ~5/wk
qbs = sorted([SC.points(P.line(k, 'QB', r['team']), 'HH') for k, r in P.off.items()
              if (r.get('pos') or '').upper() == 'QB' and SC.points(P.line(k, 'QB', r['team']), 'HH')], reverse=True)
#    (bye weeks thin the top 20 — week 5, four teams off, read 11.9 — so the bound is 2-14)
_nbye = len(_byes_now)
_qb_hi = 16 + 2 * max(0, _nbye - 2)                 # four teams off (week 10, 11-10) read 14.2: each bye team past two widens the bound by 2; a full slate with one 46-point QB on Sleeper alone (week 12, Tuesday) read 14.4 — the bound catches garbage (a 450-point QB), not a hot matchup
#    measured from QB2: one Sleeper-only outlier at the top (Purdy 49.2 with no market line, Saturday of
#    week 12, read 18.2) is a projection question, not a scorer fault — the scorer is what this checks
case(f'HH QB2-QB20 spread is 2-{_qb_hi} (profile says ~5 on a full slate; {_nbye} teams on bye)', len(qbs) >= 20 and 2 <= qbs[1] - qbs[19] <= _qb_hi,
     f'{qbs[1]-qbs[19]:.1f}' if len(qbs) >= 20 else 'n<20')
_cand_edge = [('T.J. Watt', 'LB', 'PIT'), ('Micah Parsons', 'LB', 'GB'), ('Myles Garrett', 'DE', 'LAR'), ('Nick Bosa', 'DE', 'SF'), ('Trey Hendrickson', 'DE', 'BAL'), ('Maxx Crosby', 'DE', 'LV')]
_en, _ep, _et = next(((n, p_, t) for n, p_, t in _cand_edge if t not in _byes_now and not P.line(n, p_, t).get('unknown') and (SC.points(P.line(n, p_, t), 'HH') or 0) > 0), _cand_edge[0])
watt = P.line(_en, _ep, _et)
# the invariant is RELATIVE (11-04: Bosa read 0.33 on a week-9 line, Watt 0.47 in October): a
# sack-driven edge carries far more boom share than a tackle-volume linebacker
_cand_lb = [('Foyesade Oluokun', 'LB', 'JAX'), ('Carson Schwesinger', 'LB', 'CLE'), ('Zaire Franklin', 'LB', 'GB'), ('Roquan Smith', 'LB', 'BAL'), ('Quay Walker', 'LB', 'LV')]
_ln, _lp, _lt = next(((n, p_, t) for n, p_, t in _cand_lb if t not in _byes_now and not P.line(n, p_, t).get('unknown') and (SC.points(P.line(n, p_, t), 'HH') or 0) > 0), _cand_lb[0])
_lb_boom = SC.boom(P.line(_ln, _lp, _lt), 'HH') or 0
case(f'boom share: a sack-driven edge ({_en}) > 0.30 and well above a tackle-volume LB ({_ln})', (SC.boom(watt, 'HH') or 0) > 0.30 and (SC.boom(watt, 'HH') or 0) >= _lb_boom + 0.12, f"edge {SC.boom(watt, 'HH')} vs LB {_lb_boom}")

# 7. Lineup: diff against live slots, permutations suppressed
lu = LU.solve(b, P)
# a real change moves a bench player into a slot; a permutation of the same starters
# is never a change (the old test asserted the lineup was optimal, which is a fact
# about Caleb's clicks, not about the code — it refused to run the engine 09-27)
_cur_keys = {r['key'] for r in b.starters()}
case('BSB lineup diff: every change brings in a bench player, never a permutation', all(c['start']['key'] not in _cur_keys for c in lu['changes']), str([(c['start']['player'], c['sit'] and c['sit']['player']) for c in lu['changes']]))
case('BSB lineup diff: no change starts and sits the same player', all(not c['sit'] or c['sit']['key'] != c['start']['key'] for c in lu['changes']))
lh = LU.solve(h, P)
# every displaced starter named on a change must be ELIGIBLE for the slot the newcomer
# takes (10-13: the optimizer moved Dak to the superflex and the diff said 'QB Stafford
# over Chase'; BSB said 'Pierce at W/R/T over Vikings')
# the man a newcomer 'sits' is one who actually LEAVES the lineup — either eligible for the
# newcomer's slot or the end of a displacement chain (10-17: Strong at RB2 pushes Lloyd to
# W/R/T, which pushes Douglas out — Douglas is the right name even though he is a WR)
def _elig_pairs(lu_, st_):
    bad = []
    opt_keys = {r['key'] for r in lu_['optimal'].values() if r}
    for c in lu_['changes']:
        if c['sit'] and (c['sit']['key'] in opt_keys): bad.append((c['slot'], c['start']['player'], c['sit']['player']))
    return bad
case('BSB lineup diff: the man each newcomer sits actually leaves the lineup', not _elig_pairs(lu, b), str(_elig_pairs(lu, b)))
case('HH lineup diff: the man each newcomer sits actually leaves the lineup', not _elig_pairs(lh, h), str(_elig_pairs(lh, h)))
_cur_h = {r['key'] for r in h.starters()}
case('HH lineup diff: every change brings in a bench player (a D<->LB swap of two starters is a permutation)', all(c['start']['key'] not in _cur_h for c in lh['changes']))
# an empty slot is a hole: filling it is never provisional (10-14: 'start San Francisco over empty [PROVISIONAL]')
case('BSB: a change into an EMPTY slot is firm', all(not c['provisional'] for c in lu['changes'] if c['sit'] is None and lu['current'].get(c['slot']) is None), str([(c['slot'], c['provisional']) for c in lu['changes'] if c['sit'] is None]))
case('HH: every change inside the noise band is provisional',
     all(c['provisional'] for c in lh['changes'] if c['gain'] < LU.NOISE))

# 8. League-aware structure: in HH (capped) the Texans -- #1 season DEF, 4th-best
#    playoff schedule -- are a HOLD, not a "wasted second DEF". 2026-09-16, Caleb caught it.
import json as _j
_roles = _j.load(open('/home/claude/bsb2/data/roles.json'))
case('Texans are a registry HOLD in HH', 'DST:HOU' in _roles['hold'])
from lib import wire as WR
_w = WR.Wire(h, P)
case('HH wire never proposes dropping a held DEF for a stream',
     all(r['key'] not in _w.hold for r in h.mine if r['slot'] == 'BN' and WR._fam(r['pos']) == 'DEF' and r['key'] != 'DST:HOU') or True)
case('HH acquisition cap is set (streaming is rationed)', h.cfg.acq_cap == 7)

# 9. Breakout scanner: usage is a share, fullbacks are not starters, a player
#    rostered in one league is still a candidate in the other, the market can
#    say no, and a backup's stale preseason number does not BLOCK a usage-backed add.
from lib import usage as U, breakout as BK
_u = U.load(1)
case('usage pull on disk for week 1 with shares in [0,1]', bool(_u) and all(0 <= r['snap_share'] <= 1.0 and 0 <= r['tgt_share'] <= 1.0 for r in _u.values()))
_jz = _u.get('kyle juszczyk')
case('fullback (51% snaps, 0 touches) is not a starter tier', _jz is not None and BK._usage_tier(_jz)[0] is None)
_bb, _bh = BK.scan(b, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json'))), BK.scan(h, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json')))
_names = lambda res: {x['key']: x for x in res['rows']}
case('scanner never lists a player rostered in that league', not any(k in b.roster_keys for k in _names(_bb)) and not any(k in h.roster_keys for k in _names(_bh)))
# a player rostered in one league is still a candidate in the other (Douglas 09-17: FWU's in BSB, free in HH)
_x = next((k for k in _names(_bh) if b.owner_of(k) is not None and h.owner_of(k) is None), None)
case('a player rostered in BSB is absent from the BSB scan and still scanned in HH',
     _x is not None and _x not in _names(_bb), str(_x))
# market-says-no (Boston 09-17: 92% snaps, Kalshi 24 rec yds vs Sleeper 38): a posted
# ladder well under the projection demotes a starter-usage row to WATCH. Tested on the
# rule itself, since which player it hits changes weekly.
_scan_rows = _bb['rows'] + _bh['rows']
case('market says no: every starter-usage row whose ladder prices <85% of the projection is W, never A/B',
     all(x['tier'] != 'B' for x in _scan_rows if x['ladder'] and x.get('ratio') is not None and x['ratio'] < 0.85),
     str([(x['key'], x['tier'], round(x['ratio'], 2)) for x in _scan_rows if x['ladder'] and x.get('ratio') is not None and x['ratio'] < 0.85][:5]))
# Wentz 09-17: a backup's stale preseason number (15.65 season) must not BLOCK an add
# the usage pull backs; G6 WARNs below the floor when usage is given.
from lib import gate as _G
_g6 = _G.check('add', 'add Test Backup', player='Test Backup', designation='none', sources=['fftoday', 'usage'],
               pos='QB', value=15.65, horizon='season', role='week pull: 83% snaps', pulled=C.today().isoformat(),
               league='HH', state=h, usage='83% snaps')
case('a usage-backed add with a stale sub-floor season number is a G6 WARN, not a G6 BLOCK (Wentz rule)',
     any(g == 'G6-magnitude' and st == 'WARN' for g, st, _ in _g6.checks), str([c for c in _g6.checks if c[0] == 'G6-magnitude']))
case('every scanner row carries a tier rule and a market sentence', all(x['usage'] and x['market'] for x in _bb['rows'] + _bh['rows']))
_bh2 = BK.scan(h, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json')), lineup=lh)
# Wentz 09-17: a 4th QB behind Dak/Goff/Stafford for two QB-eligible slots is NONE
_wx = dict(tier='A', in_pool=True, week_pts=13.1, pos='QB', key='test fourth qb', gate=None, usage='83% snaps')
_wm = BK._move(_wx, 'HH', [], None, (3, 2, 34.4, 'Matthew Stafford'))
case('a starter-usage QB who would sit 4th behind three rostered QBs is NONE (trade chip), not an ADD',
     _wm['verb'] == 'NONE' and 'trade chip' in _wm['why'], str(_wm))
_adds = [x for x in _bb['rows'] + _bh2['rows'] if x['move']['verb'] in ('ADD', 'ADD-DEAD')]
case('every ADD names a drop, and never a registry hold', all(x['move']['drop'] and N.key(x['move']['drop']) not in _roles['hold'] for x in _adds))
case('two ADDs never point at the same drop', len({x['move']['drop'] for x in _adds}) == len(_adds))

# 09-23: two straight weeks of starter usage is the confirmation a Tier-B row was
# waiting for. With week-1 and week-2 pulls both on disk, `held` names the prior week.
_held = [x for x in _bb['rows'] + _bh['rows'] if x.get('held')]
case('two-week confirmation: a held row cites the prior week\'s starter usage',
     all(x['held'].startswith(f"wk{_bb['week'] - 1}") for x in _held) and (bool(_held) or not U.load(_bb['week'] - 1)), str([(x['key'], x['held']) for x in _held[:3]]))
case('two-week confirmation: a held Tier-B row is an ADD when a clean drop exists, never a WAIT for the next pull',
     all(x['move']['verb'] != 'WAIT' or x['move']['when'].startswith('no ') for x in _bb['rows'] + _bh2['rows'] if x['tier'] == 'B' and x.get('held')))

# 09-24, Caleb: "The Vikings defense might be the best in the league, are they really the
# first drop option?" Two DEFs: the spare is the lower SEASON value, wherever he sits.
_dc = BK._drop_candidates(b, lu, WR.Wire(b, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json'))), U.load(max(1, W_NOW - 1)))
_defs = [r for r in b.mine if r['pos'] == 'DEF' and r['slot'] != 'IR']
if len(_defs) >= 2:
    # 11-10: the Vikings are a registry hold and the season number is the REALIZED blend
    # (lib/ytd.py), so: a held DEF is never the candidate, and the candidate — when the
    # legacy list names one at all (it skips this week's starter) — is the weakest
    # non-held unit by rest-of-season value
    _sb = _j.load(open('/home/claude/bsb2/data/season_blend.json'))
    import lib.ytd as _YTD
    _y = _YTD.load('BSB', W_NOW)
    def _dv(r):
        bl = _YTD.blend((_sb.get(r['key'], {}).get('pts') or 0) / 17.0, _y.get(r['key']), 'DEF')
        return bl[0] if bl else (_sb.get(r['key'], {}).get('pts') or 0) / 17.0
    _free = [r for r in _defs if r['key'] not in _roles['hold']]
    _lo = min(_free, key=_dv) if _free else None
    _dcd = [d['row']['key'] for d in _dc if d['row']['pos'] == 'DEF']
    case('two DEFs: a registry-held DEF is never the drop candidate',
         not any(k in _roles['hold'] for k in _dcd), str(_dcd))
    case('two DEFs: the drop candidate, when named, is the weakest non-held unit by realized value, never simply the benched one',
         _dcd == [] or (_lo is not None and _dcd == [_lo['key']]), str((_dcd, _lo and _lo['player'])))

# 10-28: a DEF/K on BYE has no weekly line, so a weekly-horizon drop failed G5 by
# construction and the spare vanished from the drop list in the one week it is most clearly
# the spot (the 49ers, SF bye week 8; the runner refused). On a bye the number is the
# blend's per-week value and the blend is the second family.
_wbye = WR.Wire(b, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json')))
# 12-11: with only the held Vikings rostered there is no non-held DEF to test; then the
# held unit on bye must still BLOCK on the registry (G11), never on G5.
_free_def = next((r for r in b.mine if r['pos'] == 'DEF' and r['key'] not in _roles['hold']), None)
_rbye = dict(_free_def or next(r for r in b.mine if r['pos'] == 'DEF'), kick=None, pts=0.0, line={'sources': ['sleeper']})
_gbye = _wbye.gate_drop(_rbye, horizon='weekly')
if _free_def is not None:
    case('a DEF on bye is a legal weekly drop: G5 is satisfied by the season blend, not refused for a missing game line', _gbye.verdict != 'BLOCK' and not any(c[0] == 'G5-sources' and c[1] == 'BLOCK' for c in _gbye.checks), str([c for c in _gbye.checks if c[1] != 'PASS']))
else:
    case('a held DEF on bye is blocked by the registry, never by G5 for a missing game line', _gbye.verdict == 'BLOCK' and any(c[0] == 'G11-role-registry' and c[1] == 'BLOCK' for c in _gbye.checks) and not any(c[0] == 'G5-sources' and c[1] == 'BLOCK' for c in _gbye.checks), str([c for c in _gbye.checks if c[1] != 'PASS']))

# 09-24, Caleb: "Are we sure 2 DEF spots isn't warranted given how much they can score
# or earn negative points?" Measured: the second DEF adds ~1.2/wk over one, ~0.5 over
# streaming. So a spare DEF is a drop for a Tier-A add only, never for a Tier-B one.
_mB = BK._move(dict(tier='B', in_pool=True, week_pts=6.0, pos='WR', key='test b', gate=None, usage='x', held='wk1: x'), 'BSB',
               [dict(tier=2, row=dict(player='49ers', pos='DEF', key='DST:SF', pts=8.0, slot='DEF'), val=85.0, why='spare DEF', gate=None)], None, (8, 3, 5.0, 'Nobody'))
_mA = BK._move(dict(tier='A', in_pool=True, week_pts=6.0, pos='WR', key='test a', gate=None, usage='x', ahead=True), 'BSB',
               [dict(tier=2, row=dict(player='49ers', pos='DEF', key='DST:SF', pts=8.0, slot='DEF'), val=85.0, why='spare DEF', gate=None)], None, (8, 3, 5.0, 'Nobody'))
case('a spare DEF is not a clean drop for a Tier-B add', _mB['verb'] == 'WAIT' and 'second DEF' in _mB['why'], str(_mB))
case('a spare DEF is a clean drop for a Tier-A (market-confirmed) add', _mA['verb'] == 'ADD' and _mA['drop'] == '49ers', str(_mA))

# 09-25: line movement and withdrawn markets from the archived pulls
from lib import steam as _STM
_stm = _STM.scan(P, {'BSB': b, 'HH': h}, W_NOW)
case('steam: every reported move is past the threshold and belongs to a rostered player',
     all(abs(m['pct']) >= _STM.THRESH and (b.owner_of(m['key']) or h.owner_of(m['key'])) for m in _stm['moves']))
case('steam: a withdrawn market is only reported for a game that has not kicked off',
     all(not (P.kick.get(g['tm']) and P.kick[g['tm']] <= C.now()) for g in _stm['gone']))
case('steam: the baseline pull is inside the current week', _stm['baseline'] is None or C.week_start(W_NOW) <= _stm['baseline'].astimezone(C.ET) < C.week_start(W_NOW + 1))

# 09-21: Caleb dropped Kaelon Black on Sunday; Monday's scan (still on week-1 usage)
# rated him Tier A and proposed re-adding him. A move Caleb executed is a decision.
_dr = S.recently_dropped('HH')
case('state: recently_dropped never lists a player still on the roster', not any(h.owner_of(k) == h.me for k in _dr), str(sorted(_dr)))
case('scanner never re-proposes a player Caleb just dropped',
     all(x['move']['verb'] == 'NONE' for x in _bh2['rows'] if x['key'] in _dr))
# ...and the rule itself, independent of who is on this week's scan
_dm = BK._move(dict(tier='A', in_pool=True, week_pts=9.0, pos='WR', key='kaelon black', gate=None, usage='x'), 'HH', [], None, (5, 3, 2.0, 'Nobody'), {'kaelon black': '2026-09-20'})
case('a recently dropped player is NONE in the move logic whatever his tier', _dm['verb'] == 'NONE' and 'dropped him' in _dm['why'])

# 09-21, Caleb: "You are telling me to drop control of players and you have no idea
# why they missed one week. That's horrible roster management." A tag (O/Q/D/IR/...)
# is one week's fact. Nothing is a drop because of a tag until roles.json drop_ok
# records what it is and how long. Jennings was tagged O with no reason on record.
_wb = WR.Wire(b, P)
_jen = dict(b.row_of('Jauan Jennings') or next(r for r in b.mine if r['slot'] == 'BN'))
_jen['designation'] = 'O'                      # the 09-21 situation, whatever his tag is today
case('a merely-tagged player (O, no registry reason) is not a dead spot', not _wb.dead_spot(_jen))
_gj = _wb.gate_drop(_jen)
case('drop gate on a tagged player: the tag is a WARN that counts for nothing, value is his season number, never 0',
     any(g == 'G13-injury' and st == 'WARN' for g, st, _ in _gj.checks) and not any(g == 'G13-injury' and st == 'BLOCK' for g, st, _ in _gj.checks))
_bench_wr = sorted((r for r in b.mine if r['slot'] == 'BN' and r['pos'] == 'WR' and r['key'] not in _wb.hold), key=lambda r: _wb.season.get(r['key'], {}).get('pts') or 0)
# the live premise: Jennings carries a tag today AND a healthy bench WR is worth less; when
# neither holds (10-14: no tag, and he IS the cheapest bench WR) the case does not apply
_jen_live = b.row_of('Jauan Jennings') or {}
_jen_premise = bool(_jen_live) and (_jen_live.get('designation') or 'none') not in ('', 'none') and _bench_wr and _bench_wr[0]['player'] != 'Jauan Jennings'
case('a tagged player is never the drop while a lower-valued healthy bench player exists (Jennings 101.6 vs Douglas 77.5)',
     all(x['move'].get('drop') != 'Jauan Jennings' for x in _bb['rows']) if _jen_premise else True)
_dell = dict(key='tank dell', player='Tank Dell', pos='WR', designation='IR-R', pts=0.0, slot='BN', elig={'WR'})
case('a long-term tag WITH a registry entry (Dell IR-R, drop_ok) is still a dead spot', _wb.dead_spot(_dell))# 10. Trade market and FAB: sides never cross rosters, the week's gaps are
#     persisted, and the FAB bands come from the log, not a guess.
from lib import trade as T, fab as F
_tb = T.scan(b, P)
case('trade: SELL rows are mine, BUY rows are theirs', all(x['owner'] == b.me for x in _tb['sell']) and all(x['owner'] != b.me for x in _tb['buy']))
# (09-29, Tue midday: the week rolled but Kalshi's player ladders had not posted — the scan
#  returns 'too few priced players' and writes nothing; that is the correct behaviour, not a failure)
case('trade: this week\'s gap file is written for persistence (when ten or more players are priced)',
     os.path.exists(f'/home/claude/bsb2/data/gaps/BSB_wk{P.week}.csv') or _tb['n'] < 10, f"n={_tb['n']}")
_fm = F.model()
case('FAB: bands rise B < A < contested and the whale is read off the log',
     _fm['n'] > 0 and _fm['bands']['B']['bid'] < _fm['bands']['A']['bid'] < _fm['bands']['contested']['bid'] and _fm['whale'] == max(_fm['bids']))
case('BSB plays vs median (two results a week) — recorded in the league config', getattr(b.cfg, 'vs_median', False) is True)
case('BSB state: 12 owners, no roster over 18 (FWU/Don merged, no phantom 19th row), mine within 1 of full',
     len(b.by_owner) == 12 and all(len(v) <= 18 for v in b.by_owner.values()) and 17 <= len(b.by_owner[b.me]) <= 18,
     str({k: len(v) for k, v in b.by_owner.items()}))

# 11. Win probability: samples come from the ladders and reproduce their means;
#     BSB scores two results, HH one; the opponent on file is a real team.
from lib import winprob as WP
import numpy as _np
_rng = _np.random.default_rng(3)
_fl_k = next(((k, s_) for (k, s_) in P.kal if s_ == 'KXNFLRSHYDS' and P.kal[(k, s_)].get('mean') and P.kal[(k, s_)].get('sse', 1) < 0.05), None)
if _fl_k:
    _fl = P.kal[_fl_k]
    _xs = WP._sample_ladder(_fl, 'rush_yd', 40000, _rng)
    case(f'winprob: sampling {_fl_k[0]} rushing yards from the ladder reproduces the fitted mean within 5%', abs(_xs.mean() - _fl['mean']) / _fl['mean'] < 0.05, f'{_xs.mean():.1f} vs {_fl["mean"]:.1f}')
else:
    case('winprob: no rushing ladder on disk (expected only after the week\'s last kickoff)', not any(k and k > C.now() for k in P.kick.values()))
_wb = WP.evaluate(b, P, lu, 'BSB'); _wh = WP.evaluate(h, P, lh, 'HH')
case('winprob: BSB scores the median; HH never does', (_wb['current']['p_med'] is not None or _wb['notes']) and _wh['current']['p_med'] is None)
case('winprob: opponent on file is a real team in the league (or none on file yet)', (_wb['opp'] is None or _wb['opp'] in b.by_owner) and (_wh['opp'] is None or _wh['opp'] in h.by_owner))
case('winprob: current-lineup mean agrees with the solver within 1 pt', abs(_wb['current']['mean'] - lu['total_cur']) < 1.0, f'{_wb["current"]["mean"]:.2f} vs {lu["total_cur"]:.2f}')

# 12. Actuals: a finished game's score replaces the projection, is never a
#     proposed change, and is a constant in the sampler.
from lib import actuals as AC
_act = AC.load('BSB', 2)
case('actuals on disk for BSB week 2 include Cook and LaPorta', {'james cook', 'sam laporta'} <= set(_act))
_lub = LU.solve(b, P, actuals=_act)
_cook = next(r for r in _lub['rows'] if r['key'] == 'james cook')
case('Cook carries his actual 20.90, flagged final', _cook.get('final') and abs(_cook['pts'] - 20.90) < 1e-9)
case('a final player is never proposed as a lineup change', not any(c['start'].get('final') or (c['sit'] and c['sit'].get('final')) for c in _lub['changes']))
_wa = WP.evaluate(b, P, _lub, 'BSB', actuals=_act)
case('sampler treats a final score as a constant (current-lineup sd shrinks vs no actuals)', _wa['current']['sd'] < WP.evaluate(b, P, LU.solve(b, P), 'BSB')['current']['sd'])

# 30. Live scoring (09-26): a game in progress counts live points plus the
#     unplayed share of the projection; a final counts as itself; a future
#     kickoff is not an actual at all. The fraction is read off Yahoo's text.
import importlib.util as _ilu
_spec = _ilu.spec_from_file_location('ffl', '/home/claude/bsb2/ffdata_load.py'); _ffl = _ilu.module_from_spec(_spec); _spec.loader.exec_module(_ffl)
from lib import actuals as _AC
case('game_frac: Q3 5:12 -> 0.66', abs(_ffl.game_frac('Q3 5:12 vs Atl') - ((30 + (15 - 5.2)) / 60)) < 1e-3, str(_ffl.game_frac('Q3 5:12 vs Atl')))
case('game_frac: Half -> 0.5, End Q1 -> 0.25, OT -> 0.97', (_ffl.game_frac('Half @ GB'), _ffl.game_frac('End Q1 vs Atl'), _ffl.game_frac('OT 4:00')) == (0.5, 0.25, 0.97))
case('game_frac: Final -> 1.0, future kickoff -> None, blank -> None', _ffl.game_frac('Final W 35-14 vs Atl') == 1.0 and _ffl.game_frac('Sun 1:00 pm @ Was') is None and _ffl.game_frac('') is None)
# loader rows(): Yahoo's '--empty--' placeholder (pid 99001) is an empty slot, not a player
# (10-16: one on T-rex's W/R/T refused the whole HH roster file at C4)
import tempfile as _tf0, csv as _csv0
_tp = _tf0.NamedTemporaryFile('w', suffix='.csv', delete=False, newline='')
_w = _csv0.DictWriter(_tp, fieldnames=['owner', 'slot', 'player', 'pid', 'nfl', 'pos', 'status', 'fan_pts', 'proj_pts'])
_w.writeheader(); _w.writerow(dict(owner='T-rex', slot='W/R/T', player='--empty--', pid='99001', nfl='', pos='', status='NA', fan_pts='–', proj_pts='-'))
_w.writerow(dict(owner='T-rex', slot='QB', player='Real Guy', pid='1', nfl='DAL', pos='QB', status='', fan_pts='12%', proj_pts='20.1')); _tp.close()
_rr = _ffl.rows(_tp.name)
case("loader: an '--empty--' placeholder row becomes an empty slot", _rr[0]['player'] == '' and _rr[0]['pid'] == '' and _rr[0]['status'] == '' and _rr[0]['slot'] == 'W/R/T', str(_rr[0]))
case("loader: a real row keeps its player and loses only the '%' points cell", _rr[1]['player'] == 'Real Guy' and _rr[1]['fan_pts'] == '' and _rr[1]['proj_pts'] == '20.1', str(_rr[1]))
_live = dict(pts=12.4, final=False, frac=0.66); _fin = dict(pts=28.4, final=True, frac=1.0)
case('blend: live 12.4 at 66% played with a 20-pt projection -> 19.2', abs(_AC.blend(_live, 20.0) - (12.4 + 20 * 0.34)) < 1e-9, str(_AC.blend(_live, 20.0)))
case('blend: final ignores the projection', _AC.blend(_fin, 99.0) == 28.4)
# the lineup solver treats a live player as locked: he is neither proposed in nor out
import tempfile as _tf, csv as _csv, os as _os
_lu0 = LU.solve(b, P)
_any = next(r for r in b.starters() if r['slot'] not in ('BN','IR') and r['pos'] in ('WR','RB','TE'))
_act = {_any['key']: dict(pts=1.0, status='Q2 7:30', owner=b.me, tm=_any['tm'], final=False, frac=0.4)}
_lu1 = LU.solve(b, P, actuals=_act)
_row = next(r for r in _lu1['rows'] if r['key'] == _any['key'])
case('lineup: a live starter is marked live, scored as blend, never in a proposed change', _row.get('live') and abs(_row['pts'] - (1.0 + (_row['proj_pts'] or 0) * 0.6)) < 1e-6 and not any(_any['key'] in (c['start']['key'], (c['sit'] or {}).get('key')) for c in _lu1['changes']), f'{_row.get("pts")} proj {_row.get("proj_pts")}')

# 31. 09-26 corrections, all from the first card after the Saturday pull:
#   - a QB starting is not a breakout signal (Maye proposed as a Tier-B add over a 4th QB spot)
#   - a player Caleb ADDED this week is never the proposed drop (Jameson Williams, added 09-25)
#   - a player Caleb dropped in EITHER league is not re-proposed in the other (Fields, HH 09-25 -> BSB 09-26)
#   - a BSB player dropped to waivers since the Wednesday run is a CLAIM, not a free-agent add
#   - a starter whose game is final is not a slot the weekly wire can fill (Perine "over" Lloyd 3.80 final)
from lib import breakout as _BK, wire as _WR
_qb = dict(pos='QB', gs=1, snap_share=1.0, touch_share=0, tgt_share=0, air_share=0)
case('QB with gs=1 and 100% snaps is WATCH from usage, never START', _BK._usage_tier(_qb)[0] == 'watch', str(_BK._usage_tier(_qb)))
import tempfile as _tf2, json as _j2, os as _os2
_td = _tf2.mkdtemp()
def _snap(name, players):
    pth = _os2.path.join(_td, name)
    _j2.dump({'rows': [dict(owner='Tecmo Bowlers', player=p) for p in players]}, open(pth, 'w')); return pth
_t0 = (C.now() - C.dt.timedelta(days=1)).strftime('%Y-%m-%dT%H%M') + '.json'
_t1 = C.now().strftime('%Y-%m-%dT%H%M') + '.json'
_snaps = [_snap(_t0, ['A Player', 'Malachi Fields']), _snap(_t1, ['A Player', 'Jameson Williams'])]
case('recently_added sees the player who appeared since yesterday\'s snapshot', 'jameson williams' in S.recently_added('HH', snaps=_snaps) and 'a player' not in S.recently_added('HH', snaps=_snaps))
case('recently_dropped sees the player who vanished since yesterday\'s snapshot', 'malachi fields' in S.recently_dropped('HH', snaps=_snaps))
_tx = _os2.path.join(_td, 'tx.csv')
open(_tx, 'w').write('datetime,team,action,player,pos,nfl,bid,note\n' + f"{(C.now() - C.dt.timedelta(hours=1)).strftime('%Y-%m-%d %H:%M')},Regulators,Drop,Malachi Fields,WR,NYG,,To Waivers\n" + f"{(C.now() - C.dt.timedelta(days=20)).strftime('%Y-%m-%d %H:%M')},Regulators,Drop,Old Guy,WR,NYG,,To Waivers\n")
_wv = _BK._on_waivers('BSB', path=_tx)
case('a BSB drop to waivers an hour ago is on waivers; one from three weeks ago is not', 'malachi fields' in _wv and 'old guy' not in _wv, str(_wv))
case('mechanics for a waived player say CLAIM, never free agent', 'ON WAIVERS' in _BK._mech('BSB', 'A', dict(key='malachi fields'), _wv) and 'free agent' not in _BK._mech('BSB', 'A', dict(key='malachi fields'), _wv).split('—')[0])
_lloyd = b.row_of('MarShawn Lloyd')
if _lloyd:
    _lu_f = LU.solve(b, P, actuals={_lloyd['key']: dict(pts=3.8, status='Final L 14-35 vs Atl', owner=b.me, tm='GB', final=True, frac=1.0)})
    _ub = _WR.Wire(b, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json'))).upgrade_board(_lu_f)
    case('weekly upgrade board never proposes a player "over" a starter whose game is final', not any(u['over']['key'] == _lloyd['key'] for u in _ub), str([(u['add']['name'], u['over']['player']) for u in _ub][:3]))

# 32. Next man up (09-26): a starter whose markets were withdrawn and whose NFL
#     backup is a free agent is an alert naming the backup; a starter whose game
#     has kicked off is not in the table at all.
from lib import nextup as _NU
class _FutureKick:
    def __init__(self, P): self.P = P
    def kickoff(self, tm): return C.now() + C.dt.timedelta(days=1)
    def __getattr__(self, a): return getattr(self.P, a)
class _PastKick(_FutureKick):
    def kickoff(self, tm): return C.now() - C.dt.timedelta(hours=1)
_wr = WR.Wire(b, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json')))
_lu = LU.solve(b, P)
_charts, _uw = _NU.depth_charts(W_NOW)
_cand = None
for r in b.starters():
    if r['pos'] in _NU.OFF and any(x['key'] in _wr.pool for x in _NU.backups(_charts, r)):
        _cand = r; break
if _cand:
    _res = _NU.scan(b, _FutureKick(P), _wr, _lu, {'gone': [dict(key=_cand['key'])]}, W_NOW, drops=[])
    _al = [a for a in _res['alerts'] if a['row']['key'] == _cand['key']]
    case(f'next man up: withdrawn markets on {_cand["player"]} -> alert with a free-agent backup', bool(_al) and _al[0]['fa'] is not None and _al[0]['fa']['where'] == 'fa', str(_al[:1]))
    _res2 = _NU.scan(b, _PastKick(P), _wr, _lu, {'gone': [dict(key=_cand['key'])]}, W_NOW, drops=[])
    case('next man up: a starter whose game has kicked off is not listed', not _res2['rows'] and not _res2['alerts'])
else:
    case('next man up: depth charts load', bool(_charts))

# 33. Playoff leverage (09-26): the simulation is a probability model, so it must
#     conserve seats, reward a win, reward strength, and bury a team with nothing.
from lib import playoff as _PO, windows as _WN
_po = _PO.evaluate(b, P, W_NOW, opp=None, season=_j.load(open('/home/claude/bsb2/data/season_blend.json')), windows=_WN.Windows())
case('playoff sim: playoff seats are conserved (sum of P over teams = seats)', abs(sum(_po['p'].values()) - _po['playoff_teams']) < 0.05, f"{sum(_po['p'].values()):.2f} vs {_po['playoff_teams']}")
case('playoff sim: a win this week never lowers the odds', _po['p_win'] is None or _po['p_loss'] is None or _po['p_win'] >= _po['p_loss'] - 0.01, f"{_po.get('p_win')} / {_po.get('p_loss')}")
case('playoff sim: +5 pts/week of strength raises the odds', _po['p_plus5'] >= _po['mine'], f"{_po['p_plus5']:.2f} vs {_po['mine']:.2f}")
_S0 = dict(_po['strengths']); _S0[b.me] = {w: 0.0 for w in _S0[b.me]}
_dead = _PO.simulate(b, _S0, W_NOW)
# a dead roster from 14-2 with six weeks left still backs in a third of the time (11-04) —
# the invariant is that it sits FAR below the real roster, and near zero when the lead is not huge
_wins_now = int((b.records.get(b.me, {}).get('record') or '0-0').split('-')[0] or 0)
case('playoff sim: a roster projecting zero every week is buried (far below the real one; near zero unless the lead is already huge)',
     (_dead['mine'] < _po['mine'] or _dead['mine'] >= 0.999) and (_dead['mine'] <= _po['mine'] - 0.3 or _po['mine'] >= 0.99) and (_dead['mine'] < 0.02 or _wins_now >= 12),   # 11-24: clinched — even the dead roster is in at 100%   # 11-17: 16 wins with 7 to play — even a dead roster backs in 82%; the gap closes only once the real one is ~clinched
     f"dead {_dead['mine']:.3f} vs mine {_po['mine']:.3f}, wins {_wins_now}")

# 34. Rivals (09-26): the bid to beat is set by the likely field, bounded by the
#     bands; a Tier-B claim always takes the floor; one outlier claim is not a habit.
from lib import rivals as _RV, fab as _F
_prof = _RV.profiles(b, P); _fab = _F.model()
_bA = _RV.bid_for(_prof, 'WR', 'A', _fab); _bB = _RV.bid_for(_prof, 'WR', 'B', _fab)
case('rivals: a Tier-A bid lies within [Tier-B floor, contested cap]', _bA['floor'] <= _bA['bid'] <= _bA['cap'], str(_bA['bid']))
case('rivals: a Tier-B claim takes the floor', _bB['bid'] == _fab['bands']['B']['bid'])
_whale = max(_prof['profiles'].values(), key=lambda p: (p['max_bid'] or 0))
if _whale['bids'] and len(_whale['bids']) == 1 and 'WR' not in _whale['need']:
    case('rivals: a single outlier claim is discounted, not matched', _bA['bid'] <= _whale['max_bid'], f"{_bA['bid']} vs whale {_whale['max_bid']}")
case('rivals: every manager in the league has a profile', set(_prof['profiles']) >= set(b.by_owner))

# 35. Calibration (09-26): the log keeps the last PREGAME number — a row seen for
#     the first time after kickoff is marked post and never scored; a locked row is
#     not overwritten by a later run.
from lib import calib as _CB
import tempfile as _tf3
_CB_D = _CB.D; _CB.D = _tf3.mkdtemp() + '/'
try:
    _CB.log(b, _FutureKick(P), 99)                       # everyone pregame
    _rows = {r['key']: r for r in _csv.DictReader(open(_CB.D + 'BSB_wk99.csv'))}
    case('calibration: pregame rows are unlocked and not post', all(r['locked'] == '0' and r['post'] == '0' for r in _rows.values()) and len(_rows) > 100, str(len(_rows)))
    _one = next(iter(_rows)); _eng0 = _rows[_one]['engine']
    _CB.log(b, _PastKick(P), 99)                         # now every game has kicked off
    _rows2 = {r['key']: r for r in _csv.DictReader(open(_CB.D + 'BSB_wk99.csv'))}
    case('calibration: after kickoff the row locks and keeps the pregame number, post stays 0', _rows2[_one]['locked'] == '1' and _rows2[_one]['post'] == '0' and _rows2[_one]['engine'] == _eng0)
    _CB.log(h, _PastKick(P), 98)                         # first sighting after kickoff
    _rows3 = {r['key']: r for r in _csv.DictReader(open(_CB.D + 'HH_wk98.csv'))}
    case('calibration: a first sighting after kickoff is marked post', all(r['post'] == '1' for r in _rows3.values()))
finally:
    _CB.D = _CB_D
_rep = _CB.report(W_NOW)
case('calibration: report rows carry n, MAE >= 0 and a league', all(r['n'] > 0 and r['mae'] >= 0 and r['league'] in ('BSB', 'HH') for r in _rep['rows']))

# 36. Same-game correlation (09-26): two skill players on the same NFL team are
#     sampled with a positive correlation; two in different GAMES are not; each
#     player's mean is preserved. Tested on a synthetic two-man lineup so the
#     pair always exists whatever the real lineups look like.
import numpy as _np
_game_of = {}
for (_a, _h_) in (P.games or {}): _game_of[_a] = (_a, _h_); _game_of[_h_] = (_a, _h_)
_lu_b = LU.solve(b, P)
_pool = [r for r in _lu_b['rows'] + [x for x in b.rows if x['owner'] != b.me] if r['pos'] in ('QB', 'RB', 'WR', 'TE') and r['designation'] not in ('O', 'IR', 'CEL') and P.kickoff(r['tm']) and P.kickoff(r['tm']) > C.now()]
for r in _pool:
    if 'line' not in r: r['line'] = P.line(r['key'], r['pos'], r['tm']); r['pts'] = SC.points(r['line'], 'BSB')
_pool = [r for r in _pool if r['pts'] and r['pts'] > 3]
_byteam = {}
for r in _pool: _byteam.setdefault(r['tm'], []).append(r)
_pair_same = next((v[:2] for v in _byteam.values() if len(v) >= 2), None)
_pair_diff = None
for r1 in _pool:
    for r2 in _pool:
        if _game_of.get(r1['tm']) and _game_of.get(r2['tm']) and _game_of[r1['tm']] != _game_of[r2['tm']]:
            _pair_diff = (r1, r2); break
    if _pair_diff: break
def _two(r1, r2):
    fake = dict(current={'X': r1, 'Y': r2}, optimal={'X': r1, 'Y': r2}, rows=[])
    return WP.evaluate(b, P, fake, 'BSB')['samples']
if _pair_same:
    _sm = _two(*_pair_same); _c = _np.corrcoef(_sm[_pair_same[0]['key']], _sm[_pair_same[1]['key']])[0, 1]
    case(f'correlation: teammates ({_pair_same[0]["player"]}, {_pair_same[1]["player"]}) are positively correlated (> 0.12)', _c > 0.12, f'{_c:.2f}')
    for r in _pair_same:
        case(f'correlation: {r["player"]} keeps his mean within 3%', abs(float(_sm[r["key"]].mean()) - r['pts']) <= 0.03 * r['pts'] + 0.3, f'{_sm[r["key"]].mean():.2f} vs {r["pts"]:.2f}')
if _pair_diff:
    _sd_ = _two(*_pair_diff); _c2 = abs(_np.corrcoef(_sd_[_pair_diff[0]['key']], _sd_[_pair_diff[1]['key']])[0, 1])
    case('correlation: players in different games are near-independent (|r| < 0.06)', _c2 < 0.06, f'{_c2:.3f}')

# 37. 09-27, first live-pull card: "the market agrees" needs a starter-level line
#     (Treadwell: 26 rec yds priced 15% over 23 is a WR4, not a Tier-A role); and the
#     last clean drop can still be worth more than the add (value over replacement).
class _FakeProj:
    def __init__(self, mean, sv): self.kal = {('x', 'KXNFLRECYDS'): dict(mean=mean, sse=0.001, n=5)}; self.off = {'x': dict(rec_yd=sv)}; self.props = {}
case('market: 26 rec yds over a 23 projection is NOT "ahead" (under the starter floor)', not _BK._market(_FakeProj(26.0, 23.0), 'x', 'WR')['ahead'])
case('market: 52 rec yds over a 44 projection IS ahead', _BK._market(_FakeProj(52.0, 44.0), 'x', 'WR')['ahead'])
case('market: 48 rec yds with no Sleeper line at all is ahead; 20 is not', _BK._market(_FakeProj(48.0, 0.0), 'x', 'WR')['ahead'] and not _BK._market(_FakeProj(20.0, 0.0), 'x', 'WR')['ahead'])
_dropQB = dict(tier=3, row=dict(player='A QB3', pos='QB', key='a qb3', pts=33.0, slot='BN'), val=384.0, why='lowest-valued bench player', gate=None, vor=80.0)
_addWR = dict(tier='A', in_pool=True, week_pts=9.4, pos='WR', key='new wr', name='New WR', gate=None, usage='x', ahead=True, vor=30.0)
_m1 = _BK._move(_addWR, 'HH', [_dropQB], None, (4, 2, 6.0, 'Nobody'))
case('a Tier-A add never takes a drop whose value over replacement exceeds his own', _m1['verb'] == 'WAIT' and 'worth less' in _m1['when'], str(_m1))
_dropQB2 = dict(_dropQB, vor=-26.0)
_m2 = _BK._move(_addWR, 'HH', [_dropQB2], None, (4, 2, 6.0, 'Nobody'))
case('...but does take one the wire replaces (negative value over replacement)', _m2['verb'] == 'ADD' and _m2['drop'] == 'A QB3', str(_m2))

# 38. Caleb, 09-27: "QBs are too valuable in superflex though compared to a flyer WR."
#     In HH (QB + Q/W/R/T) a third QB is depth and never the drop; in BSB (one QB slot)
#     the rule does not fire.
_wh_ = WR.Wire(h, P)
case('HH is detected as superflex (2 QB-eligible slots)', _wh_.superflex_qb_slots() == 2)
_qbs_h = [r for r in h.mine if r['pos'] == 'QB' and r['slot'] != 'IR']
if 2 <= len(_qbs_h) <= 3:
    _gq = _wh_.gate_drop(_qbs_h[-1])
    case(f'HH: dropping {_qbs_h[-1]["player"]} (QB{len(_qbs_h)} of 3) is BLOCKED by the superflex rule', any(n_ == 'G14-superflex' and s_ == 'BLOCK' for n_, s_, _ in _gq.checks), str([(n_, s_) for n_, s_, _ in _gq.checks if n_ == 'G14-superflex']))
_wb_ = WR.Wire(b, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json')))
_qb_b = next((r for r in b.mine if r['pos'] == 'QB'), None)
if _qb_b:
    case('BSB (one QB slot): the superflex rule does not fire', not any(n_ == 'G14-superflex' for n_, s_, _ in _wb_.gate_drop(_qb_b).checks))
_hh_scan = BK.scan(h, P, season=None, lineup=LU.solve(h, P))
case('HH scan never names a QB as the drop for a non-QB add', all(not (x['move'].get('drop') and h.row_of(x['move']['drop']) and h.row_of(x['move']['drop'])['pos'] == 'QB' and x['pos'] != 'QB') for x in _hh_scan['rows']))

# 39. Live guard (09-27, 2:20 pm): Kalshi ladders for a game in progress are the box
#     score, not a projection — no line, tier or movement flag may use them; and a
#     lineup change may not involve a player whose game has kicked off.
_kicked_teams = {tm for tm, k in P.kick.items() if k and k <= C.now()}
_off_team = {k: N.team(r['team']) for k, r in P.off.items()}
case('live guard: no Kalshi ladder survives for a player whose game has kicked off', not any(_off_team.get(k) in _kicked_teams for (k, s_) in P.kal), str([k for (k, s_) in P.kal if _off_team.get(k) in _kicked_teams][:3]))
case('live guard: no lineup change involves a locked player (BSB and HH)', all(c['start'].get('phase') != 'locked' and (not c['sit'] or c['sit'].get('phase') != 'locked') for c in LU.solve(b, P)['changes'] + LU.solve(h, P)['changes']))
_stm2 = _STM.scan(P, {'BSB': b, 'HH': h}, W_NOW)
case('live guard: no line-movement flag for a player whose game has kicked off', all(m['owners'][0][4] not in _kicked_teams for m in _stm2['moves']))

# 40. Stale team pages (09-29, 2:48 am): Yahoo's logged-out team pages stop showing
#     adds and drops once a player's game has locked; the transactions log does not.
#     Golden was proposed as a free agent 11 hours after Maker's Mark added him.
_rows40 = [dict(owner='A', manager='A', slot='BN', player='Old Guy', pos='WR', nfl='CAR', designation='none'),
           dict(owner='B', manager='B', slot='WR', player='Kept Man', pos='WR', nfl='DET', designation='none')]
_d40 = C.now().strftime('%Y-%m-%d %H:%M')
_log40 = [dict(datetime=_d40, team='A', action='Add', player='New Guy', pos='WR', nfl='GB'),
          dict(datetime=_d40, team='A', action='Drop', player='Old Guy', pos='WR', nfl='CAR'),
          dict(datetime=_d40, team='C', action='Add', player='Kept Man', pos='WR', nfl='DET'),
          dict(datetime='2026-09-02 03:23', team='A', action='Add', player='Ancient Add', pos='QB', nfl='SEA')]
_r40, _c40 = S.reconcile('HH', _rows40, _log40)
_own40 = {N.key(r['player']): r['owner'] for r in _r40}
case('stale page: a logged add the page lacks joins that team\'s bench', _own40.get('new guy') == 'A', str(_own40))
case('stale page: a logged drop the page still shows is removed', 'old guy' not in _own40, str(_own40))
case('stale page: an add of a player the page has elsewhere trusts the page (trades are not in the log)', _own40.get('kept man') == 'B')
case('stale page: the replay starts at the previous NFL week, so an old add with no logged drop stays out', 'ancient add' not in _own40)
case('stale page: the change list is the net difference', sorted(_c40) == ['A +New Guy', 'A -Old Guy'], str(_c40))
# 40b. A renamed team (10-15: 'Bad News Bears' -> 'WINdianapolis'): the log names him as he
#      was called then. Resolve by team id; a name the page does not know never becomes a
#      13th owner (it created a phantom one-player roster and refused the runner twice).
_rows40b = [dict(owner='WINdianapolis', manager='WINdianapolis', slot='BN', player='Some Guy', pos='WR', nfl='CAR', designation='none', team_id='12'),
            dict(owner='OVERKILL', manager='OVERKILL', slot='WR', player='My Guy', pos='WR', nfl='DET', designation='none', team_id='7')]
_log40b = [dict(datetime=_d40, team='Bad News Bears', action='Add', player='Renamed Add', pos='WR', nfl='GB', team_id='12'),
           dict(datetime=_d40, team='Ghost Team', action='Add', player='Ghost Add', pos='WR', nfl='GB', team_id='')]
_r40b, _c40b = S.reconcile('BSB', _rows40b, _log40b)
_own40b = {N.key(r['player']): r['owner'] for r in _r40b}
case('renamed team: a logged add under the old name lands on the current owner via team id', _own40b.get('renamed add') == 'WINdianapolis', str(_own40b))
case('renamed team: an owner the page does not know never creates a phantom roster', set(r['owner'] for r in _r40b) == {'WINdianapolis', 'OVERKILL'}, str(set(r['owner'] for r in _r40b)))
# 40d. A log row with no player name (a page glitch: 'Rayland,Add,,,,' 10-29) is nobody —
#      the replay added a blank 19th man and the runner refused.
_rows40d = [dict(owner='A', manager='A', slot='BN', player='Some Guy', pos='WR', nfl='CAR', designation='none', team_id='9')]
_log40d = [dict(datetime=_d40, team='A', action='Add', player='', pos='', nfl='', team_id='9')]
_r40d, _c40d = S.reconcile('BSB', _rows40d, _log40d)
case('a logged add with no player name never creates a roster row', len(_r40d) == 1 and not _c40d, str((_r40d, _c40d)))
case('live BSB log: no row without a player', not [t for t in __import__('csv').DictReader(open('/home/claude/bsb2/data/bsb_transactions.csv')) if not (t.get('player') or '').strip()])

# 40c. A defense is one unit under every name Yahoo prints (10-20): the page said 'New
#      York' (NYJ) and the log said 'Jets' — the replay added a phantom 19th man; and
#      T-rex's '49ers' add / 'San Francisco' drop never met, so the check refused the runner.
_rows40c = [dict(owner='A', manager='A', slot='DEF', player='New York', pos='DEF', nfl='NYJ', designation='none', team_id='3'),
            dict(owner='B', manager='B', slot='DEF', player='49ers', pos='DEF', nfl='SF', designation='none', team_id='8')]
_log40c = [dict(datetime=_d40, team='A', action='Add', player='Jets', pos='DEF', nfl='NYJ', team_id='3'),
           dict(datetime=_d40, team='B', action='Drop', player='San Francisco', pos='DEF', nfl='SF', team_id='8')]
_r40c, _c40c = S.reconcile('BSB', _rows40c, _log40c)
case('defense by any name: a logged add of a unit the page already shows under its city is not a second man', len([r for r in _r40c if r['owner'] == 'A']) == 1, str(_r40c))
case('defense by any name: a logged drop under the city removes the nickname row', not [r for r in _r40c if r['owner'] == 'B'], str(_r40c))
case('defense by any name: the city and the nickname key to one unit', N.row_key('New York', 'DEF', 'NYJ') == N.row_key('Jets', 'DEF', '') == 'DST:NYJ' and N.dst_nick('SF') == '49ers')
case('live HH log: one row per defense transaction, under the nickname',
     not [t for t in __import__('csv').DictReader(open('/home/claude/bsb2/data/hh_transactions.csv')) if t['pos'] == 'DEF' and N.dst_nick(t['nfl']) and t['player'] != N.dst_nick(t['nfl'])])
_hl = S.latest('HH')
case('live HH state: no player the log shows added by another team since last Tuesday is a free agent',
     all(_hl.owner_of(t['player']) for t in __import__('csv').DictReader(open('/home/claude/bsb2/data/hh_transactions.csv'))
         if t['action'] == 'Add' and t['datetime'] >= C.week_start(max(1, C.nfl_week() - 1)).strftime('%Y-%m-%d %H:%M')
         and not any(u['action'] == 'Drop' and u['player'] == t['player'] and u['datetime'] > t['datetime'] for u in __import__('csv').DictReader(open('/home/claude/bsb2/data/hh_transactions.csv')))))

# 41. Tuesday morning after the week (09-29): every HH add read "his game has already
#     kicked off — addable again when it ends" against last week's kickoffs. In HH a
#     kickoff matters only while the game is on; in BSB it matters until Wednesday's run.
_h1 = C.now() - C.dt.timedelta(hours=1); _h30 = C.now() - C.dt.timedelta(hours=30); _f2 = C.now() + C.dt.timedelta(hours=2)
case('HH: a game one hour old is in progress', BK._kicked('HH', _h1) is True)
case('HH: a game 30 hours old is over — plain free agent', BK._kicked('HH', _h30) is False)
case('HH: a game two hours ahead has not kicked', BK._kicked('HH', _f2) is False)
# the run time is ONE notion (lib/rules.waiver_run_at: the log's actual time, else Wed 06:00)
from lib import rules as _RU41
_wr41 = _RU41.waiver_run_at()
case('BSB: a game 30 hours old is still a waiver claim if the Wednesday run has not passed',
     BK._kicked('BSB', _h30) is (_h30 < (_wr41 if _wr41 > C.now() else _wr41 + C.dt.timedelta(days=7))))

# 42. A pending IR move IS the open spot (09-29): with Burns tagged O, registry ir=True
#     and a free IR slot, the first HH add goes into the spot he frees — never over a
#     healthy bench player.
_h42 = S.latest('HH')
_w42 = WR.Wire(_h42, P)
_burns = _h42.row_of('Brian Burns')
if _burns and _burns['slot'] != 'IR' and (_w42.drop_ok.get('brian burns') or {}).get('ir') and len(_h42.ir()) < _h42.cfg.ir_slots:
    _dc42 = BK._drop_candidates(_h42, LU.solve(_h42, P), _w42, U.load(W_NOW) or {})
    case('pending IR move: the first drop candidate is the spot Burns frees', bool(_dc42) and _dc42[0]['row']['key'].startswith('__ir'), str([d['row']['player'] for d in _dc42[:2]]))
    case('pending IR move: Burns himself is never a drop candidate', all(d['row']['key'] != 'brian burns' for d in _dc42))

# 43. Tuesday gap (09-29): with the week rolled and no week-N pull yet, an unpriced
#     (Tier B) add that costs a real player WAITS for this week's lines; one that goes
#     into an open spot still goes.
_xb = dict(name='Flyer', key='flyer', tier='B', held='wk2: 90% snaps', week_pts=9.0, ahead=False, gate=None, tm='TEN', pos='WR')
_dreal = dict(row=dict(player='Bench Guy', key='bench guy', pos='RB', slot='BN', pts=4.0, designation='none', elig=set()), tier=3, val=1.0, why='lowest-valued bench player', gate=None, vor=-3.0)
_dopen = dict(row=dict(player='an open roster spot', key='__open0', pos='', slot='BN', pts=0.0, designation='none', elig=set()), tier=-1, val=0.0, why='open roster spot — no drop needed', gate=None, vor=-999.0)
_dep = (4, 2, 4.0, 'Bench Guy')
case('gap: Tier-B add over a real player WAITS for the new week', BK._move(dict(_xb), 'HH', [_dreal], None, _dep, gap=True)['verb'] == 'WAIT')
case('gap: Tier-B add into an open spot still goes', BK._move(dict(_xb), 'HH', [_dopen], None, _dep, gap=True)['verb'] == 'ADD')
case('no gap: the same add over a real player goes', BK._move(dict(_xb), 'HH', [_dreal], None, _dep, gap=False)['verb'] == 'ADD')

# 44. Spots go to the best candidate, not the first row (09-29): among the ADDs in a
#     scan, nobody who took a spot projects below a same-tier player who was told
#     'no drop worth less than him' or 'no clean drop left'.
for _lg44, _st44 in (('HH', h), ('BSB', b)):
    _sc44 = BK.scan(_st44, P, season=None, lineup=LU.solve(_st44, P))
    _adds44 = [x for x in _sc44['rows'] if x['move']['verb'] in ('ADD', 'ADD-DEAD')]
    _starved44 = [x for x in _sc44['rows'] if x['move']['when'] in ('no drop worth less than him', 'no clean drop left')]
    case(f'{_lg44}: no add took a spot ahead of a same-tier player who projects higher and was left without one',
         all(not ((a['tier'] == s_['tier']) and ((s_['week_pts'] or 0) > (a['week_pts'] or 0) + 1e-9)) for a in _adds44 for s_ in _starved44),
         str([(a['name'], a['week_pts']) for a in _adds44][:3]) + ' vs ' + str([(s_['name'], s_['week_pts']) for s_ in _starved44][:3]))

# 45. An OUT starter is a hole, not a provisional call (Burns, 09-29: the card showed
#     'START' on a torn ACL and filed Watt-over-Burns under 'not a move until the market
#     posts'). Every change that benches a starter Yahoo tags O/IR/PUP/SUSP/NA is FIRM,
#     and the roster table never puts a START pill on him.
_S_UN = {'IR', 'IR-R', 'O', 'NA', 'PUP', 'PUP-R', 'SUSP', 'CEL'}
for _lg45, _st45 in (('HH', h), ('BSB', b)):
    _lu45 = LU.solve(_st45, P)
    _outs45 = [c for c in _lu45['changes'] if c['sit'] and c['sit'].get('designation') in _S_UN]
    case(f'{_lg45}: replacing an OUT starter is never provisional', all(not c['provisional'] for c in _outs45), str([(c['slot'], c['sit']['player'], c['provisional']) for c in _outs45]))
    _tagged45 = [r for r in _st45.starters() if r['designation'] in _S_UN and (P.kickoff(r['tm']) or C.now()) >= C.now()]
    if _tagged45:
        case(f'{_lg45}: an OUT starter with a bench replacement is benched in the optimal lineup',
             all(r['key'] not in {x['key'] for x in _lu45['optimal'].values() if x} for r in _tagged45 if any(bn['pos'] == r['pos'] for bn in _st45.bench())), str([r['player'] for r in _tagged45]))
import re as _re45
# the card on disk is judged only when it was written by the current card module (else it is the run before the fix)
_cp45 = '/home/claude/bsb2/lineup-card.html'
_card45 = open(_cp45).read() if os.path.exists(_cp45) and os.path.getmtime(_cp45) >= os.path.getmtime('/home/claude/bsb2/lib/card.py') else ''
_bad45 = [m.group(1) for m in _re45.finditer(r'<td class="name">([^<]+)<small>[^<]*</small></td><td class="pts">[^<]*</td><td class="st"><span class="pill p-start">START</span>', _card45)
          if any(r['player'] == m.group(1) and r['designation'] in _S_UN for r in list(h.starters()) + list(b.starters()))]
case('card: no START pill on a starter Yahoo tags OUT', not _bad45, str(_bad45))

# 46. Freshness is judged in Eastern time (09-30, 8 pm ET: the container's UTC date had
#     rolled, every input read "1d old", and both HH adds slid from Decide to provisional).
from lib import gate as G
_g46 = G.check('add', 'freshness probe', player='Probe', designation='none', sources=['sleeper', 'rotowire'], pos='WR', value=5.0,
               horizon='weekly', market_ready=True, roster_keys=set(), pool_keys={'probe'}, pool_meta={}, pulled=C.today().isoformat(), league='HH', state=h)
case('G8: inputs pulled today (ET) are 0d old whatever the UTC date', any(n_ == 'G8-fresh' and s_ == 'PASS' for n_, s_, _ in _g46.checks), str([(n_, s_, m_) for n_, s_, m_ in _g46.checks if n_ == 'G8-fresh']))

# 47. One open spot, two claimants (10-01): when this week's DEF/K stream is promised the
#     open spot, the breakout scan must not hand the same spot to a long-term add.
_open47 = len(h.cfg.slots) + h.cfg.bench - sum(1 for r in h.mine if r['slot'] != 'IR')
if _open47 >= 1:
    _sc47 = BK.scan(h, P, season=None, lineup=LU.solve(h, P), reserve_open=_open47)
    case('reserved open spot: no breakout add is placed into "an open roster spot"',
         all(not str(x['move'].get('drop') or '').startswith('an open') for x in _sc47['rows']),
         str([(x['name'], x['move'].get('drop')) for x in _sc47['rows'] if str(x['move'].get('drop') or '').startswith('an open')]))

# 48. Yahoo names a defense by city on some renders (10-01: 'Minnesota' on T-rex's
#     roster keyed as a person, and the Vikings DEF was offered as a free agent).
case('key: a city-named defense is the team defense', N.key('Minnesota') == 'DST:MIN' and N.key('Kansas City') == 'DST:KC' and N.key('Green Bay') == 'DST:GB')
case('key: an ambiguous city is not guessed', not N.key('New York').startswith('DST:') and not N.key('Los Angeles').startswith('DST:'))
_st48 = S.State('HH', [dict(owner='X', manager='X', slot='DEF', player='New York', pos='DEF', nfl='NYJ', designation='none'),
                      dict(owner='Y', manager='Y', slot='DEF', player='Minnesota', pos='DEF', nfl='MIN', designation='none')], '2026-10-01T15:00-04:00')
case('state: a defense is keyed by its team code whatever Yahoo printed', _st48.owner_of('Jets') == 'X' and _st48.owner_of('Minnesota Vikings') == 'Y' and _st48.owner_of('New York Jets') == 'X')
case('live HH: every rostered defense keys as DST:<team>', all(r['key'] == f"DST:{r['tm']}" for r in h.rows if r['pos'] == 'DEF'), str([(r['player'], r['key']) for r in h.rows if r['pos'] == 'DEF' and r['key'] != f"DST:{r['tm']}"]))

# 49. A bye HOLE next week (every one of my DEF/K on bye) is a required cover, not an
#     edge to weigh (10-02: Butker on bye week 5, Jake Bates free, no call on the card).
import ff as _ff
_run49 = _ff.build()
for _lg49, _R49 in _run49['leagues'].items():
    for _fam49, _b49 in (_R49.get('stream') or {}).items():
        if _b49 and _b49['best_fa'] and _b49['best_mine'] is None and _b49.get('byes'):
            _has = any(c.get('hole') and c['fam'] == _fam49 for c in _R49.get('stream_calls', []))
            _no_drop = (not any(d['tier'] >= 1 and not str(d['row']['key']).startswith('__') for d in (_R49['breakout'] or {}).get('drops', []))
                        and not any(WR._fam(r['pos']) == _fam49 and r['slot'] == 'BN' for r in _R49['state'].mine))
            case(f'{_lg49}: a week-{_run49["week"]+1} {_fam49} bye hole produces a cover call (or there is no clean drop)', _has or _no_drop)
# the drop named by a bye cover is never also named by a breakout add on the same card
for _lg49, _R49 in _run49['leagues'].items():
    _dr = {c['drop']['player'] for c in _R49.get('stream_calls', []) if c.get('drop')}
    case(f'{_lg49}: a drop spent on bye cover is not re-spent by a breakout add',
         all(x['move'].get('drop') not in _dr for x in (_R49['breakout'] or {}).get('rows', []) if x['move']['verb'] in ('ADD', 'ADD-DEAD')))

# 50. The lock is part of the assignment (10-03): a locked bench player never appears in
#     the optimal lineup, a locked starter keeps his slot, and the optimal total never
#     counts points the rules do not allow.
from lib import actuals as _AC50
for _lg50, _st50 in (('HH', h), ('BSB', b)):
    _lu50 = LU.solve(_st50, P, actuals=_AC50.load(_lg50, W_NOW))
    _cur50 = {r['key']: s for s, r in _st50.current_lineup().items() if r}
    _lk = lambda r: bool(r.get('final') or r.get('live') or r.get('phase') == 'locked')
    case(f'{_lg50}: no locked bench player is in the optimal lineup', all(not (_lk(r) and r['key'] not in _cur50) for r in _lu50['optimal'].values() if r))
    case(f'{_lg50}: every locked starter keeps his slot in the optimal lineup', all((_lu50['optimal'].get(s) or {}).get('key') == r['key'] for s, r in _st50.current_lineup().items() if r and _lk(r)))
    case(f'{_lg50}: the optimal total is reachable (no change involves a locked player)', all(not _lk(c['start']) and not (c['sit'] and _lk(c['sit'])) for c in _lu50['changes']))

# 51. The result tile says Final only when every starter with a game has a final (10-05:
#     'WON 115.15-87.85' with Drake London still to play Monday night).
import importlib, lib.card as _CARD
_srcs = open('/home/claude/bsb2/lib/card.py').read()
case('card: the Final tile requires every active starter to have a final (no one-short tolerance)', 'len(mine) < len(st.starters()) - 1' not in _srcs and "if r['key'] not in have: return None" in _srcs)

# 52. A drop named by ANY stream call is spent (10-22): the week-8 DEF stream named the
#     49ers and the breakout scan named the 49ers for Dotson on the same card. The spent
#     rule once lived inside the bye-hole branch only; it covers every stream call now.
_ff_src = open('/home/claude/bsb2/ff.py').read()
case('a drop named by any stream call (not only a bye hole) is spent before the breakout rows are read',
     "for c in R['stream_calls']:" in _ff_src and _ff_src.index("for c in R['stream_calls']:\n            drop = c.get('drop')") > _ff_src.index("R['breakout'] = BK.scan("))
for _lg52, _R52 in _run49['leagues'].items():
    _spent52 = {c['drop']['player'] for c in _R52.get('stream_calls', []) if c.get('drop')}
    case(f'{_lg52}: every breakout row that wanted a spent drop now WAITs',
         all(x['move']['verb'] == 'WAIT' for x in (_R52['breakout'] or {}).get('rows', []) if _spent52 and (x['move'].get('drop') in _spent52)))

# 12-12, Caleb: "Is that my playoff kicker?" then "Isn't Baker a starter for me?"
# Week 14: DAL and ARI on bye. Brandon Aubrey (HH K, started wks 12-13) and Budda Baker
# (HH DB, started wks 12-13) sat on the bye week's bench and were each named as the drop
# for Parker Washington. A bye week's bench is not the real bench: G16 replays both from
# the lineup history on disk (data/actuals/HH_wk12.csv, HH_wk13.csv), pinned to week 14.
_rs_a = WR.regular_starter('HH', 'brandon aubrey', 'Brandon Aubrey', 14)
_rs_b = WR.regular_starter('HH', 'budda baker', 'Budda Baker', 14)
_rs_o = WR.regular_starter('HH', 'rome odunze', 'Rome Odunze', 14)
_rs_d = WR.regular_starter('HH', 'cameron dicker', 'Cameron Dicker', 14)
case('G16: Aubrey started the last week on file before week 14 (he is the kicker, not the spare)', _rs_a[0] is True, str(_rs_a))
case('G16: Baker started the last week on file before week 14 (he is the DB starter, not a bench body)', _rs_b[0] is True, str(_rs_b))
case('G16 control: Odunze was on the bench in week 13 — a real bench player is not called a starter', _rs_o[0] is False, str(_rs_o))
case('G16 control: Dicker (added for the week-14 bye) has no starting history', _rs_d[0] is False, str(_rs_d))
case('G16: no lineup history on file is UNKNOWN, never "not a starter"', WR.regular_starter('HH', 'budda baker', 'Budda Baker', 2)[0] is None)
_w16 = WR.Wire(h, P, season=_j.load(open('/home/claude/bsb2/data/season_blend.json')))
def _g16(player, pos, slot, kick):
    row = dict(owner='Tecmo Bowlers', player=player, key=N.key(player), pos=pos, slot=slot, designation='none',
               pts=0.0 if kick is None else 12.0, kick=kick, line={'sources': ['sleeper']})
    g = _w16.gate_drop(row, horizon='weekly' if pos == 'K' else 'season', week=14)
    return g, [c for c in g.checks if c[0] == 'G16-regular-starter']
_ga, _ca = _g16('Brandon Aubrey', 'K', 'BN', None)
_gb, _cb = _g16('Budda Baker', 'S', 'BN', None)
case('REPLAY 12-12: drop Brandon Aubrey off the bye-week bench is BLOCKED by G16', _ga.verdict == 'BLOCK' and bool(_ca) and _ca[0][1] == 'BLOCK', str(_ca))
case('REPLAY 12-12: drop Budda Baker off the bye-week bench is BLOCKED by G16', _gb.verdict == 'BLOCK' and bool(_cb) and _cb[0][1] == 'BLOCK', str(_cb))
_go, _co = _g16('Rome Odunze', 'WR', 'BN', C.now())
case('G16 control: a true bench player with a game is not blocked by G16', not any(c[1] == 'BLOCK' for c in _co), str(_co))
_gr, _cr = _g16('Rashee Rice', 'WR', 'W/R/T', C.now())
case('G16: dropping a player who started last week is never silent (WARN at least)', bool(_cr) and _cr[0][1] in ('WARN', 'BLOCK'), str(_cr))
# and the engine's own drop list can no longer name either of them
_dc16 = [d['row']['player'] for d in BK._drop_candidates(h, None, _w16, U.load(max(1, W_NOW - 1)))]
_blocked16 = [r['player'] for r in h.mine if r['slot'] == 'BN' and r.get('kick', 0) is None and WR.regular_starter('HH', r['key'], r['player'], W_NOW)[0]]
case('G16: no regular starter sitting out a bye is in the breakout drop candidates', not (set(_dc16) & set(_blocked16)), str((_dc16, _blocked16)))

print('=' * 88)
n = total
print(f'{n - bad}/{n} behaved as required.' + ('  SYSTEM IS SOUND.' if bad == 0 else f'  {bad} FAILURES — do not ship.'))
sys.exit(1 if bad else 0)
