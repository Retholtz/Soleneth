"""
Elite Dangerous BGS, Conflict, Community Goal & Powerplay 2.0 Ambient Chatter Engine.

Pure, deterministic (RNG-injectable) helpers for:
- Extracting active galactic signals (Community Goals, BGS minor-faction states,
  Powerplay 2.0 tug-of-war, and Conflicts) from `bgs_powerplay.py` snapshots or
  ambient radio fallback context.
- Weighting and selecting which signal (if any) drives the next radio turn using
  fixed, state-driven probability splits:
    * Community Goal in system: 70% CG / 30% everything else
    * Non-CG multi-signal pool: BGS State 50 / Powerplay 30 / Conflict 20
    * Engagement split vs. normal ambient traffic:
        - War / Civil War: 60% / 40%
        - Humanitarian Crises (Famine, Outbreak, Drought, Blight, Natural Disaster): 60% / 40%
        - Collapse & Chaos (Infrastructure Failure, Lockdown, Civil Unrest,
          Pirate Attack, Terrorist Attack): 60% / 40%
        - Powerplay 2.0: 50% / 50%
        - Economic & Social (Boom, Investment, Expansion, Bust, Retreat,
          Public Holiday, Civil Liberty): 40% / 60%
        - Election (non-violent conflict): 40% / 60%
- Scoring conflict momentum (losing badly / losing / tied / winning / winning decisively / pending)
  for frantic pleas vs. confident gloating, plus contested stake prioritization.
- Selecting non-carrier real system facilities for supercruise distress broadcasts.
- Synthesizing state-appropriate NPC ship roles.
- Building prompt directives, supercruise distress prompts, and two-way Comms Exchange
  JSON prompts + strict response parsing.
"""

from __future__ import annotations

import json
import random
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

BGS_HUMANITARIAN_STATES = frozenset({
    "famine",
    "outbreak",
    "drought",
    "blight",
    "naturaldisaster",
    "natural disaster",
})

BGS_COLLAPSE_CHAOS_STATES = frozenset({
    "infrastructurefailure",
    "infrastructure failure",
    "lockdown",
    "civilunrest",
    "civil unrest",
    "pirateattack",
    "pirate attack",
    "terroristattack",
    "terrorist attack",
})

BGS_ECONOMIC_SOCIAL_STATES = frozenset({
    "boom",
    "investment",
    "expansion",
    "bust",
    "retreat",
    "publicholiday",
    "public holiday",
    "civilliberty",
    "civil liberty",
})

BGS_CONFLICT_STATES = frozenset({
    "war",
    "civilwar",
    "civil war",
    "election",
})

DISTRESSED_FACILITY_STATES = BGS_HUMANITARIAN_STATES | BGS_COLLAPSE_CHAOS_STATES

ENGAGEMENT_PROBS: Dict[str, float] = {
    "community_goal": 0.70,
    "conflict_war": 0.60,
    "humanitarian_crisis": 0.60,
    "collapse_chaos": 0.60,
    "powerplay": 0.50,
    "economic_social": 0.40,
    "conflict_election": 0.40,
}

SIGNAL_CATEGORY_WEIGHTS: Dict[str, float] = {
    "bgs_state": 50.0,
    "powerplay": 30.0,
    "conflict": 20.0,
}

SUPERCRUISE_FACILITY_DISTRESS_PROB: float = 0.45
COMMS_EXCHANGE_PROB: float = 0.08
COMMS_EXCHANGE_COOLDOWN_SEC: float = 420.0

_CARRIER_CALLSIGN_RE = re.compile(r"^[A-Za-z0-9]{3}-[A-Za-z0-9]{3}$")

_STATE_DISPLAY_NAMES: Dict[str, str] = {
    "famine": "Famine",
    "outbreak": "Outbreak",
    "drought": "Drought",
    "blight": "Blight",
    "naturaldisaster": "Natural Disaster",
    "natural disaster": "Natural Disaster",
    "infrastructurefailure": "Infrastructure Failure",
    "infrastructure failure": "Infrastructure Failure",
    "lockdown": "Lockdown",
    "civilunrest": "Civil Unrest",
    "civil unrest": "Civil Unrest",
    "pirateattack": "Pirate Attack",
    "pirate attack": "Pirate Attack",
    "terroristattack": "Terrorist Attack",
    "terrorist attack": "Terrorist Attack",
    "boom": "Boom",
    "investment": "Investment",
    "expansion": "Expansion",
    "bust": "Bust",
    "retreat": "Retreat",
    "publicholiday": "Public Holiday",
    "public holiday": "Public Holiday",
    "civilliberty": "Civil Liberty",
    "civil liberty": "Civil Liberty",
    "war": "War",
    "civilwar": "Civil War",
    "civil war": "Civil War",
    "election": "Election",
}

_POWER_ALLEGIANCE: Dict[str, str] = {
    "aisling duval": "Empire",
    "arissa lavigny-duval": "Empire",
    "denton patreus": "Empire",
    "zemina torval": "Empire",
    "felicia winters": "Federation",
    "jerome archer": "Federation",
    "zachary hudson": "Federation",
    "edmund mahon": "Alliance",
    "nakato kaine": "Alliance",
    "archon delaine": "Independent",
    "li yong-rui": "Independent",
    "pranav antal": "Independent",
    "yuri grom": "Independent",
}

_SYNTH_CALLSIGN_PREFIXES: Tuple[str, ...] = (
    "ALP", "VKT", "KIL", "NVX", "SOL", "LKN", "ZPG", "GTM",
    "FDL", "BRV", "CRV", "DLT", "ECH", "FLC", "GLD", "HZN",
    "ION", "JPR", "KST", "LNX", "MRK", "NBL", "ORN", "PNT",
)

# Each tuple: (ship_type, role, topic_hint, is_wanted)
_BGS_SHIP_POOLS: Dict[str, List[Tuple[str, str, str, bool]]] = {
    "conflict_war_losing": [
        ("Federal Dropship", "Desperate Dropship Pilot", "rushing reinforcements into a losing conflict zone and begging for backup", False),
        ("Vulture", "Battered Combat Pilot", "calling out failing shields and pleading for independent commanders to tip the fight", False),
        ("Alliance Chieftain", "Frontline Mercenary", "holding a crumbling conflict zone line and calling for immediate air support", False),
        ("Orca", "Medevac Pilot", "evacuating wounded ground crews while the sector falls under heavy fire", False),
        ("Krait MkII", "Hard-Pressed Gunship", "running low on multicannon ammo and pleading for anyone listening to drop in", False),
    ],
    "conflict_war_winning": [
        ("Python Mark II", "Confident Strike Ace", "gloating about rolling over rival fighters and pressing the advantage", False),
        ("Alliance Chieftain", "Victory Wing Lead", "taunting the opposing faction's collapsing defenses on open comms", False),
        ("Krait MkII", "Triumphant Gunship", "bragging about claiming the contested conflict zone before the next tick", False),
        ("Federal Dropship", "Assault Dropship", "delivering triumphantly confident drop troops while mocking rival morale", False),
        ("Imperial Courier", "Forward Recon Ace", "calling out routed enemy wings falling back across the system", False),
    ],
    "conflict_war_tied": [
        ("Alliance Chieftain", "Conflict Zone Veteran", "calling out a brutal stalemate and urging independent pilots to tip the score", False),
        ("Vulture", "Interceptor Pilot", "reporting heavy back-and-forth skirmishing with neither side yielding ground", False),
        ("Python Mark II", "Tactical Mercenary", "assessing the knife-edge battle before the daily tick locks the result", False),
        ("Federal Dropship", "Combat Transport", "hauling replacement squads into a contested meat-grinder", False),
    ],
    "conflict_war_pending": [
        ("Type-10 Defender", "Munitions Convoy", "hauling armor plating and ammo ahead of imminent hostilities", False),
        ("Krait MkII", "Mercenary Scout", "sizing up rival staging areas before war officially breaks out", False),
        ("Imperial Courier", "Recon Dispatch", "delivering mobilization orders ahead of the coming tick", False),
    ],
    "conflict_election": [
        ("Imperial Courier", "Campaign Courier", "rushing encrypted poll data packets ahead of the tally deadline", False),
        ("Orca", "Diplomatic Yacht", "ferrying faction spin-doctors and debate observers between ports", False),
        ("Cobra Mark V", "Ballot Runner", "weaving through traffic to drop off time-sensitive election data", False),
        ("Lynx Highliner", "Campaign Shuttle", "broadcasting partisan slogans and urging voters to swing the poll", False),
    ],
    "humanitarian_crisis": [
        ("Type-9 Heavy", "Relief Freighter", "hauling emergency food and relief supplies to starving or quarantined communities", False),
        ("Type-8 Transporter", "Medical Convoy", "running priority basic medicines and water purifiers on a tight clock", False),
        ("Cobra Mark V", "Aid Shuttle", "carrying urgent humanitarian rations to desperate surface settlements", False),
        ("Orca", "Evacuation Liner", "moving displaced families and medical staff away from the crisis zone", False),
        ("Type-7 Transporter", "Supply Convoy", "coordinating relief drop-offs and begging escorts to watch for opportunists", False),
    ],
    "collapse_chaos": [
        ("Type-8 Transporter", "Distress Freighter", "calling for escort coverage while dodging raiders or curfew sweeps", False),
        ("Python Mark II", "Bounty Hunter", "hunting pirates and opportunists exploiting the system's chaos", False),
        ("Viper Mark III", "System Authority Enforcer", "enforcing emergency lockdown checkpoints and clearing hostile wakes", False),
        ("Corsair", "Lockdown Patrol", "sweeping dark lanes and warning ships to submit to security scans", False),
        ("Cobra Mark V", "Blockade Runner", "griping about jammed checkpoints and running cool past patrols", True),
        ("Krait MkII", "Opportunist Raider", "circling weakened lanes looking for unescorted hulls", True),
    ],
    "powerplay": [
        ("Python Mark II", "Powerplay Enforcer", "patrolling the sector for pledged power interests and checking rival wakes", False),
        ("Type-9 Heavy", "Fortification Hauler", "delivering reinforcement supplies to shore up power control progress", False),
        ("Alliance Chieftain", "Garrison Patrol", "sweeping the supercruise lane against undermining operatives", False),
        ("Corsair", "Undermining Raider", "disrupting rival power logistics and challenging enemy enforcers", True),
        ("Kestrel Mark II", "Courier Operative", "running high-priority powerplay dispatch packets across the system", False),
    ],
    "community_goal": [
        ("Panther Clipper", "CG Bulk Hauler", "hauling massive tonnage toward the active Community Goal tier target", False),
        ("Type-9 Heavy", "CG Cargo Lifter", "lining up with heavy traffic chasing the Community Goal contribution push", False),
        ("Alliance Chieftain", "CG Combat Escort", "running escort and bounty sweeps to protect Community Goal contributors", False),
        ("Type-8 Transporter", "CG Material Runner", "making rapid turnaround loops to push the Community Goal closer to the next tier", False),
    ],
    "economic_social": [
        ("Type-9 Heavy", "Boom Merchant", "cashing in on soaring trade margins and bragging about full cargo bays", False),
        ("Lynx Highliner", "Holiday Charter", "carrying cheerful crowds and extra traffic during local celebrations", False),
        ("Type-8 Transporter", "Syndicate Broker", "griping about thin margins, layoffs, or contracting markets", False),
        ("Type-7 Transporter", "Evacuation Hauler", "packing up branch inventory as a retreating faction pulls out", False),
        ("Dolphin", "Tourism Shuttle", "shuttling sightseers and traders enjoying prosperous orbital lanes", False),
    ],
}

_DISTRESS_SUPPLY_GUIDANCE: Dict[str, str] = {
    "famine": (
        "CRITICAL CRISIS: FAMINE. People here are running dangerously low on food and starving. "
        "Broadcast a desperate, human plea for independent pilots to haul food shipments "
        "(such as Food Cartridges, Fruit and Vegetables, Grain, or Animal Meat)."
    ),
    "outbreak": (
        "CRITICAL CRISIS: OUTBREAK. Medical wards are overwhelmed and quarantine protocols are strained. "
        "Broadcast an urgent plea for Basic Medicines and medical relief deliveries."
    ),
    "drought": (
        "CRITICAL CRISIS: DROUGHT. Reservoirs and hydroponics bays are failing under severe water shortages. "
        "Broadcast an urgent plea for Water, Water Purifiers, and agricultural relief."
    ),
    "blight": (
        "CRITICAL CRISIS: BLIGHT. Crop blight is wiping out local harvests and food reserves are plummeting. "
        "Broadcast an urgent plea for Agronomic Treatment and emergency food supplies."
    ),
    "naturaldisaster": (
        "CRITICAL CRISIS: NATURAL DISASTER. Structural damage and displaced residents have overwhelmed local relief crews. "
        "Broadcast an urgent plea for emergency relief supplies, medicines, and power parts."
    ),
    "infrastructurefailure": (
        "CRITICAL CRISIS: INFRASTRUCTURE FAILURE. Rolling power blackouts, failing life support, and offline dock services "
        "are pushing the facility to the brink. Broadcast an urgent plea for Machinery and Power Generators."
    ),
    "pirateattack": (
        "CRITICAL CRISIS: PIRATE ATTACK. Armed raiders are hitting inbound and outbound ships near the facility. "
        "Broadcast an urgent warning and call for bounty hunters and combat pilots to intervene."
    ),
    "terroristattack": (
        "CRITICAL CRISIS: TERRORIST ATTACK. Security is responding to sabotage threats and emergency evacuations are underway. "
        "Broadcast a tense alert urging cautious approach and assistance."
    ),
    "lockdown": (
        "ALERT: LOCKDOWN. Security forces have clamped down on traffic, inspections are heavy, and dock operations are restricted. "
        "Broadcast a grim checkpoint warning or call for bounty hunters to restore order."
    ),
    "civilunrest": (
        "ALERT: CIVIL UNREST. Riots and dockside disruptions are flaring up around the facility. "
        "Broadcast a strained warning to keep engines warm and watch for hostile traffic."
    ),
}


def _norm_state_key(raw: Any) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip().lower())


def _compact_state_key(raw: Any) -> str:
    return re.sub(r"[\s_-]+", "", str(raw or "").strip().lower())


def _display_state_name(raw: Any) -> str:
    norm = _norm_state_key(raw)
    if norm in _STATE_DISPLAY_NAMES:
        return _STATE_DISPLAY_NAMES[norm]
    comp = _compact_state_key(raw)
    for k, v in _STATE_DISPLAY_NAMES.items():
        if _compact_state_key(k) == comp:
            return v
    # Split CamelCase fallback
    spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", str(raw or "").strip())
    return re.sub(r"\s+", " ", spaced).strip() or "Unknown"


def classify_bgs_state(raw_state: Any) -> Optional[str]:
    """Classifies a BGS state token into its behavioral archetype, or None if inactive/conflict."""
    comp = _compact_state_key(raw_state)
    norm = _norm_state_key(raw_state)
    if not comp or comp == "none":
        return None
    if comp in BGS_CONFLICT_STATES or norm in BGS_CONFLICT_STATES:
        return None
    if comp in BGS_HUMANITARIAN_STATES or norm in BGS_HUMANITARIAN_STATES:
        return "humanitarian_crisis"
    if comp in BGS_COLLAPSE_CHAOS_STATES or norm in BGS_COLLAPSE_CHAOS_STATES:
        return "collapse_chaos"
    if comp in BGS_ECONOMIC_SOCIAL_STATES or norm in BGS_ECONOMIC_SOCIAL_STATES:
        return "economic_social"
    return None


def _is_conflict_state_token(raw_state: Any) -> bool:
    comp = _compact_state_key(raw_state)
    norm = _norm_state_key(raw_state)
    return comp in BGS_CONFLICT_STATES or norm in BGS_CONFLICT_STATES


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _weighted_choice(
    items: List[Tuple[Any, float]],
    rng: Callable[[], float],
) -> Any:
    total = sum(max(0.0, float(w)) for _, w in items)
    if total <= 0.0:
        return items[0][0]
    pick = float(rng()) * total
    running = 0.0
    for item, weight in items:
        running += max(0.0, float(weight))
        if pick <= running:
            return item
    return items[-1][0]


def _extract_state_names(raw_list: Any) -> List[str]:
    out: List[str] = []
    if not isinstance(raw_list, list):
        return out
    for item in raw_list:
        if isinstance(item, dict):
            s = str(item.get("State_Localised") or item.get("State") or item.get("name") or "").strip()
        else:
            s = str(item or "").strip()
        if s and s.lower() != "none" and s not in out:
            out.append(s)
    return out


def _trim_sentence(text: str) -> str:
    cleaned = str(text or "").strip().strip("\"' \n")
    if not cleaned:
        return ""
    if re.search(r'[.!?…]["\']?$', cleaned):
        return cleaned
    matches = list(re.finditer(r'[.!?…]["\']?(?=\s|$)', cleaned))
    if matches and matches[-1].end() >= 12:
        return cleaned[:matches[-1].end()].strip()
    return cleaned


def extract_galactic_signals(
    star_system: str,
    bgs_snapshot: Optional[Dict[str, Any]] = None,
    ctx: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Collects active Community Goals, BGS faction states, Conflicts, and Powerplay 2.0
    telemetry for `star_system`. Trusts `bgs_snapshot` blocks only when their
    `star_system` matches (case-insensitive, or when `star_system` is empty); falls
    back to `ctx` (`system_factions`, `system_conflicts`, `system_powerplay`).
    """
    sys_clean = str(star_system or "").strip()
    sys_low = sys_clean.lower()
    snap = bgs_snapshot if isinstance(bgs_snapshot, dict) else {}
    context = ctx if isinstance(ctx, dict) else {}

    def _sys_matches(candidate: Any) -> bool:
        c = str(candidate or "").strip().lower()
        if not sys_low:
            return bool(c)
        return bool(c) and c == sys_low

    # 1. Community Goals (strictly in this system, incomplete, not expired)
    community_goals: List[Dict[str, Any]] = []
    cg_block = snap.get("community_goals") if isinstance(snap.get("community_goals"), dict) else {}
    for g in (cg_block.get("goals") or []):
        if not isinstance(g, dict):
            continue
        g_sys = str(g.get("system") or "").strip().lower()
        if not sys_low or g_sys != sys_low:
            continue
        if bool(g.get("is_complete")):
            continue
        rem_sec = g.get("time_remaining_sec")
        if rem_sec is not None:
            try:
                if int(rem_sec) <= 0:
                    continue
            except (TypeError, ValueError):
                pass
        community_goals.append(dict(g))

    # 2. BGS Factions & Conflicts
    bgs_block = snap.get("bgs") if isinstance(snap.get("bgs"), dict) else {}
    use_snap_bgs = bool(bgs_block) and _sys_matches(bgs_block.get("star_system"))

    if use_snap_bgs:
        factions = [dict(f) for f in (bgs_block.get("factions") or []) if isinstance(f, dict)]
        conflicts = [dict(c) for c in (bgs_block.get("conflicts") or []) if isinstance(c, dict)]
        ctrl_faction = str(bgs_block.get("controlling_faction") or context.get("controlling_faction") or "").strip()
    else:
        factions = [dict(f) for f in (context.get("system_factions") or []) if isinstance(f, dict)]
        conflicts = [dict(c) for c in (context.get("system_conflicts") or []) if isinstance(c, dict)]
        ctrl_faction = str(context.get("controlling_faction") or "").strip()

    bgs_states: List[Dict[str, Any]] = []
    conflict_factions_seen: Dict[str, List[Dict[str, Any]]] = {}

    for fac in factions:
        fname = str(fac.get("name") or "").strip()
        if not fname:
            continue
        allegiance = str(fac.get("allegiance") or context.get("allegiance") or "Independent").strip()
        is_ctrl = bool(fac.get("is_controlling") or (ctrl_faction and fname.lower() == ctrl_faction.lower()))
        inf_raw = _safe_float(fac.get("influence_pct"), -1.0)
        if inf_raw < 0.0:
            raw_inf = _safe_float(fac.get("influence"), 0.0)
            inf_pct = round(raw_inf * 100.0 if 0.0 < raw_inf <= 1.0 else raw_inf, 1)
        else:
            inf_pct = round(inf_raw, 1)
        happiness = str(fac.get("happiness") or "").strip()

        active_list: List[str] = []
        f_state = str(fac.get("faction_state") or "").strip()
        if f_state and f_state.lower() != "none":
            active_list.append(f_state)
        for st in _extract_state_names(fac.get("active_states")):
            if st.lower() not in {x.lower() for x in active_list}:
                active_list.append(st)

        pending_list = [
            st for st in _extract_state_names(fac.get("pending_states"))
            if st.lower() not in {x.lower() for x in active_list}
        ]

        for st_name in active_list:
            if _is_conflict_state_token(st_name):
                conflict_factions_seen.setdefault(_compact_state_key(st_name), []).append({
                    "name": fname,
                    "allegiance": allegiance,
                    "stake": "",
                    "won_days": 0,
                })
                continue
            category = classify_bgs_state(st_name)
            if not category:
                continue
            weight = 1.0
            if is_ctrl:
                weight *= 2.5
            if category in ("humanitarian_crisis", "collapse_chaos"):
                weight *= 2.0
            weight *= 0.5 + min(1.0, max(0.0, inf_pct) / 50.0)
            bgs_states.append({
                "faction_name": fname,
                "allegiance": allegiance,
                "is_controlling": is_ctrl,
                "influence_pct": inf_pct,
                "happiness": happiness,
                "state_name": _display_state_name(st_name),
                "state_key": _compact_state_key(st_name),
                "category": category,
                "is_pending": False,
                "weight": round(weight, 4),
            })

        for st_name in pending_list:
            if _is_conflict_state_token(st_name):
                continue
            category = classify_bgs_state(st_name)
            if not category:
                continue
            weight = 0.35
            if is_ctrl:
                weight *= 2.5
            if category in ("humanitarian_crisis", "collapse_chaos"):
                weight *= 2.0
            weight *= 0.5 + min(1.0, max(0.0, inf_pct) / 50.0)
            bgs_states.append({
                "faction_name": fname,
                "allegiance": allegiance,
                "is_controlling": is_ctrl,
                "influence_pct": inf_pct,
                "happiness": happiness,
                "state_name": _display_state_name(st_name),
                "state_key": _compact_state_key(st_name),
                "category": category,
                "is_pending": True,
                "weight": round(weight, 4),
            })

    # Synthesize fallback conflict record when minimal mocks only set FactionState=War/CivilWar/Election
    if not conflicts and conflict_factions_seen:
        for ckey, cfacs in conflict_factions_seen.items():
            war_type = "election" if ckey == "election" else ("civilwar" if ckey == "civilwar" else "war")
            f1 = cfacs[0]
            f2 = cfacs[1] if len(cfacs) >= 2 else {"name": "a rival faction", "stake": "", "won_days": 0}
            conflicts.append({
                "war_type": war_type,
                "status": "active",
                "faction1": {
                    "name": f1.get("name", ""),
                    "stake": f1.get("stake", ""),
                    "won_days": _safe_int(f1.get("won_days"), 0),
                },
                "faction2": {
                    "name": f2.get("name", ""),
                    "stake": f2.get("stake", ""),
                    "won_days": _safe_int(f2.get("won_days"), 0),
                },
            })

    # 3. Powerplay 2.0
    pp_block = snap.get("system_powerplay") if isinstance(snap.get("system_powerplay"), dict) else {}
    use_snap_pp = bool(pp_block) and _sys_matches(pp_block.get("star_system"))
    src_pp = pp_block if use_snap_pp else (context.get("system_powerplay") if isinstance(context.get("system_powerplay"), dict) else {})

    pledge_block = snap.get("pledge") if isinstance(snap.get("pledge"), dict) else {}
    pledged_power = str(pledge_block.get("power") or "").strip()

    ctrl_power = str((src_pp or {}).get("controlling_power") or "").strip()
    powers = [str(p).strip() for p in ((src_pp or {}).get("powers") or []) if str(p or "").strip()]
    pp_state = str((src_pp or {}).get("powerplay_state") or "").strip()
    if pp_state.lower() == "unoccupied" and not powers and not ctrl_power:
        pp_state = ""

    powerplay: Optional[Dict[str, Any]] = None
    if ctrl_power or powers or pp_state:
        powerplay = {
            "controlling_power": ctrl_power,
            "powers": powers,
            "powerplay_state": pp_state,
            "control_progress": (src_pp or {}).get("control_progress"),
            "reinforcement": (src_pp or {}).get("reinforcement"),
            "undermining": (src_pp or {}).get("undermining"),
            "stance": str((src_pp or {}).get("stance") or "Neutral").strip(),
            "pledged_power": pledged_power,
        }

    # Build quick faction allegiance lookup
    faction_allegiances = {
        str(f.get("name") or "").strip().lower(): str(f.get("allegiance") or context.get("allegiance") or "Independent").strip()
        for f in factions
        if str(f.get("name") or "").strip()
    }

    return {
        "star_system": sys_clean,
        "controlling_faction": ctrl_faction,
        "community_goals": community_goals,
        "bgs_states": bgs_states,
        "conflicts": conflicts,
        "powerplay": powerplay,
        "faction_allegiances": faction_allegiances,
    }


def score_conflict_side(
    conflict: Dict[str, Any],
    preferred_faction: str = "",
    rng: Optional[Callable[[], float]] = None,
) -> Dict[str, Any]:
    """
    Chooses the speaking side of a conflict and scores its momentum/tone from
    `won_days`, `status`, and `war_type`.
    """
    rand_fn = rng or random.random
    f1 = conflict.get("faction1") if isinstance(conflict.get("faction1"), dict) else {}
    f2 = conflict.get("faction2") if isinstance(conflict.get("faction2"), dict) else {}

    f1_name = str(f1.get("name") or "Faction Alpha").strip()
    f2_name = str(f2.get("name") or "Faction Beta").strip()
    pref_low = str(preferred_faction or "").strip().lower()

    if pref_low and pref_low == f1_name.lower():
        own, rival = f1, f2
    elif pref_low and pref_low == f2_name.lower():
        own, rival = f2, f1
    else:
        if float(rand_fn()) < 0.5:
            own, rival = f1, f2
        else:
            own, rival = f2, f1

    speaking_faction = str(own.get("name") or "Local Faction").strip()
    rival_faction = str(rival.get("name") or "rival forces").strip()
    own_stake = str(own.get("stake") or "").strip()
    rival_stake = str(rival.get("stake") or "").strip()
    own_days = _safe_int(own.get("won_days"), 0)
    rival_days = _safe_int(rival.get("won_days"), 0)

    war_type = str(conflict.get("war_type") or "war").strip().lower()
    is_election = "election" in war_type
    status = str(conflict.get("status") or "").strip()
    is_pending = status.lower() == "pending"

    diff = own_days - rival_days
    if is_pending:
        momentum = "pending"
        pace = "natural"
    elif diff <= -2 or (rival_days >= 3 and own_days <= 1):
        momentum = "losing_badly"
        pace = "brisk"
    elif diff == -1:
        momentum = "losing"
        pace = "brisk"
    elif diff >= 2:
        momentum = "winning_decisively"
        pace = "relaxed"
    elif diff == 1:
        momentum = "winning"
        pace = "natural"
    else:
        momentum = "tied"
        pace = "natural"

    own_stake_txt = f" to save {own_stake}" if own_stake else ""
    rival_stake_txt = f" and taking {rival_stake}" if rival_stake else ""

    if is_election:
        if momentum == "pending":
            tone_guidance = (
                f"Election campaigns are heating up between {speaking_faction} and {rival_faction}. "
                "Sound sharp and politically charged as polling opens after the next tick."
            )
        elif momentum in ("losing_badly", "losing"):
            tone_guidance = (
                f"You represent {speaking_faction}, trailing {rival_faction} ({own_days} to {rival_days} days won) in the election. "
                f"Sound frantic and desperate, urging independent couriers to deliver data and swing public support{own_stake_txt} before the tick."
            )
        elif momentum in ("winning_decisively", "winning"):
            tone_guidance = (
                f"You represent {speaking_faction}, leading {rival_faction} ({own_days} to {rival_days} days won) in the election. "
                f"Sound smug and gloating over strong polling numbers{rival_stake_txt}, mocking the opposition's campaign."
            )
        else:
            tone_guidance = (
                f"You represent {speaking_faction}, deadlocked with {rival_faction} ({own_days} to {rival_days} days won) in the election. "
                "Sound tense over razor-thin margins and push couriers to tilt the vote."
            )
    else:
        if momentum == "pending":
            tone_guidance = (
                f"War is PENDING between {speaking_faction} and {rival_faction}. "
                "Sound tense and mobilizing — pilots hauling ammo, scouting lanes, and bracing for Conflict Zones to open after the next tick."
            )
        elif momentum == "losing_badly":
            tone_guidance = (
                f"You represent {speaking_faction}, getting crushed by {rival_faction} ({own_days} to {rival_days} days won) in an active war. "
                f"Sound FRANTIC, strained, and desperate — begging independent commanders and mercenaries to drop into Conflict Zones{own_stake_txt} before it's too late!"
            )
        elif momentum == "losing":
            tone_guidance = (
                f"You represent {speaking_faction}, falling behind {rival_faction} ({own_days} to {rival_days} days won) in an active war. "
                f"Sound urgent and pressured — calling for immediate combat assistance in Conflict Zones{own_stake_txt} before the daily tick."
            )
        elif momentum == "winning_decisively":
            tone_guidance = (
                f"You represent {speaking_faction}, dominating {rival_faction} ({own_days} to {rival_days} days won) in an active war. "
                f"Sound cocky, triumphant, and gloating — mocking {rival_faction}'s collapsing lines{rival_stake_txt}."
            )
        elif momentum == "winning":
            tone_guidance = (
                f"You represent {speaking_faction}, leading {rival_faction} ({own_days} to {rival_days} days won) in an active war. "
                f"Sound confident and boastful — pressing the advantage in Conflict Zones{rival_stake_txt}."
            )
        else:
            tone_guidance = (
                f"You represent {speaking_faction}, tied in a bitter stalemate with {rival_faction} ({own_days} to {rival_days} days won). "
                "Sound gritty and determined, rallying independent pilots to break the tie before the next tick."
            )

    return {
        "war_type": war_type,
        "is_election": is_election,
        "status": status or "active",
        "speaking_faction": speaking_faction,
        "rival_faction": rival_faction,
        "own_stake": own_stake,
        "rival_stake": rival_stake,
        "own_won_days": own_days,
        "rival_won_days": rival_days,
        "momentum": momentum,
        "pace": pace,
        "tone_guidance": tone_guidance,
    }


def _build_bgs_state_directive(entry: Dict[str, Any], star_system: str) -> str:
    fname = entry["faction_name"]
    state_name = entry["state_name"]
    skey = entry["state_key"]
    category = entry["category"]
    is_ctrl = bool(entry.get("is_controlling"))
    inf_pct = _safe_float(entry.get("influence_pct"), 0.0)
    is_pending = bool(entry.get("is_pending"))

    if is_ctrl:
        scope_txt = f"controlling faction '{fname}' ({inf_pct:.1f}% influence, affecting the wider system)"
    else:
        scope_txt = (
            f"minor faction '{fname}' ({inf_pct:.1f}% influence — attribute this plight specifically to '{fname}', "
            f"NOT the entire {star_system or 'system'})"
        )

    pending_prefix = f"PENDING {state_name.upper()} (about to take hold after the next tick)" if is_pending else f"ACTIVE {state_name.upper()}"

    if skey in _DISTRESS_SUPPLY_GUIDANCE and not is_pending:
        flavor = _DISTRESS_SUPPLY_GUIDANCE[skey]
    elif category == "humanitarian_crisis":
        flavor = (
            f"Humanitarian crisis ({state_name}) straining local life support, food, or medical supplies. "
            "Refer to urgent relief convoys or shortages."
        )
    elif category == "collapse_chaos":
        flavor = (
            f"Security or infrastructure turmoil ({state_name}) disrupting traffic and safety. "
            "Refer to tense patrols, raids, checkpoints, or emergency advisories."
        )
    elif skey == "boom":
        flavor = "Boom economy: soaring trade profits, busy shipping lanes, and flush merchants bragging about margins."
    elif skey == "investment":
        flavor = "Investment boom: heavy capital inflows, packed order books, and booming infrastructure optimism."
    elif skey == "expansion":
        flavor = "Expansion push: logistics ships staging to project influence into neighboring star systems."
    elif skey == "bust":
        flavor = "Economic Bust: sluggish markets, thin profit margins, and grumpy haulers looking for better prices."
    elif skey == "retreat":
        flavor = "Faction Retreat: gloomy morale as personnel pack up and prepare to withdraw from the system."
    elif skey == "publicholiday":
        flavor = "Public Holiday: festive traffic, relaxed dock crews, and cheerful chatter across the lanes."
    elif skey == "civilliberty":
        flavor = "Civil Liberty: open-market enthusiasm, light customs chatter, and relaxed civic morale."
    else:
        flavor = f"Reflect the local mood of {state_name} naturally over open comms."

    return f"BGS STATE ({pending_prefix}) for {scope_txt}: {flavor}"


def _build_powerplay_directive(pp: Dict[str, Any], star_system: str) -> str:
    ctrl_power = str(pp.get("controlling_power") or "").strip()
    powers = pp.get("powers") or []
    pp_state = str(pp.get("powerplay_state") or "").strip()
    stance = str(pp.get("stance") or "Neutral").strip()
    reinf = pp.get("reinforcement")
    underm = pp.get("undermining")

    owner = ctrl_power or (", ".join(powers[:2]) if powers else "rival Powers")
    state_part = f" (state: {pp_state})" if pp_state else ""

    tug_txt = ""
    if isinstance(reinf, (int, float)) and isinstance(underm, (int, float)) and (reinf > 0 or underm > 0):
        if underm > reinf:
            tug_txt = f" Undermining pressure ({int(underm):,}) is currently outpacing reinforcement ({int(reinf):,}) — defenders sound strained while saboteurs boast."
        elif reinf > underm:
            tug_txt = f" Reinforcement ({int(reinf):,}) is outpacing undermining ({int(underm):,}) — loyalists sound firmly in control."
        else:
            tug_txt = f" Control tug-of-war is tight (reinforcement {int(reinf):,} vs. undermining {int(underm):,})."

    stance_hint = f" (system is {stance} relative to local pledged traffic)" if stance and stance.lower() != "neutral" else ""
    return (
        f"POWERPLAY 2.0 in {star_system or 'this system'}: Controlled/contested by {owner}{state_part}{stance_hint}.{tug_txt} "
        "Include powerplay patrol checks, fortification hauling, propaganda, or undermining chatter."
    )


def _build_cg_directive(goal: Dict[str, Any], star_system: str) -> str:
    title = str(goal.get("title") or "active Community Goal").strip()
    station = str(goal.get("station") or "").strip()
    activity = str(goal.get("activity_type") or "").strip()
    cur_tier = str(goal.get("current_tier") or goal.get("tier_reached") or "").strip()
    max_tier = str(goal.get("max_tier") or "").strip()
    rem_label = str(goal.get("time_remaining_label") or "").strip()

    bits = [f"COMMUNITY GOAL IN {star_system or 'THIS SYSTEM'}: '{title}'"]
    if station:
        bits.append(f"at {station}")
    if activity:
        bits.append(f"(activity: {activity})")
    if cur_tier:
        bits.append(f"[tier {cur_tier}/{max_tier}]" if max_tier else f"[tier {cur_tier}]")
    if rem_label and rem_label.lower() != "ended":
        bits.append(f"[{rem_label} remaining]")
    header = " ".join(bits)
    return (
        f"{header}. Heavy traffic, haulers, escorts, and opportunists are converging here for the initiative — "
        "reference the surge of activity, cargo runs, or tier progress naturally without inventing fake credit payouts."
    )


def _make_bgs_context(entry: Dict[str, Any], star_system: str) -> Dict[str, Any]:
    cat = entry["category"]
    distress_eligible = (cat in ("humanitarian_crisis", "collapse_chaos")) and not bool(entry.get("is_pending"))
    pace = "brisk" if distress_eligible else "natural"
    return {
        "kind": "bgs_state",
        "category": cat,
        "state_name": entry["state_name"],
        "state_key": entry["state_key"],
        "faction_name": entry["faction_name"],
        "allegiance": entry.get("allegiance") or "Independent",
        "is_controlling": bool(entry.get("is_controlling")),
        "influence_pct": entry.get("influence_pct", 0.0),
        "is_pending": bool(entry.get("is_pending")),
        "pace": pace,
        "distress_eligible": distress_eligible,
        "directive": _build_bgs_state_directive(entry, star_system),
    }


def _make_conflict_context(
    conflict: Dict[str, Any],
    faction_allegiances: Dict[str, str],
    preferred_faction: str,
    rng: Callable[[], float],
) -> Dict[str, Any]:
    detail = score_conflict_side(conflict, preferred_faction=preferred_faction, rng=rng)
    is_elec = detail["is_election"]
    cat = "conflict_election" if is_elec else "conflict_war"
    speaking = detail["speaking_faction"]
    alleg = faction_allegiances.get(speaking.lower(), "Independent")
    distress_eligible = (not is_elec) and (detail["status"].lower() != "pending")
    return {
        "kind": "conflict",
        "category": cat,
        "state_name": "Election" if is_elec else ("Civil War" if "civil" in detail["war_type"] else "War"),
        "state_key": "election" if is_elec else "war",
        "faction_name": speaking,
        "allegiance": alleg,
        "is_controlling": False,
        "influence_pct": 0.0,
        "is_pending": detail["status"].lower() == "pending",
        "pace": detail["pace"],
        "distress_eligible": distress_eligible,
        "conflict_detail": detail,
        "directive": detail["tone_guidance"],
    }


def _make_powerplay_context(pp: Dict[str, Any], star_system: str) -> Dict[str, Any]:
    ctrl_power = str(pp.get("controlling_power") or "").strip()
    alleg = _POWER_ALLEGIANCE.get(ctrl_power.lower(), "Independent") if ctrl_power else "Independent"
    return {
        "kind": "powerplay",
        "category": "powerplay",
        "state_name": str(pp.get("powerplay_state") or "Powerplay"),
        "state_key": "powerplay",
        "faction_name": ctrl_power or (pp.get("powers") or ["Powerplay Command"])[0],
        "allegiance": alleg,
        "is_controlling": bool(ctrl_power),
        "influence_pct": 0.0,
        "is_pending": False,
        "pace": "natural",
        "distress_eligible": False,
        "powerplay_detail": pp,
        "directive": _build_powerplay_directive(pp, star_system),
    }


def _pick_non_cg_signal(
    signals: Dict[str, Any],
    *,
    preferred_faction: str,
    rng: Callable[[], float],
    apply_engagement_roll: bool = True,
) -> Optional[Dict[str, Any]]:
    bgs_states = list(signals.get("bgs_states") or [])
    conflicts = list(signals.get("conflicts") or [])
    pp = signals.get("powerplay")
    star_system = str(signals.get("star_system") or "").strip()
    fac_allegs = signals.get("faction_allegiances") or {}

    weighted_cats: List[Tuple[str, float]] = []
    if bgs_states:
        weighted_cats.append(("bgs_state", SIGNAL_CATEGORY_WEIGHTS["bgs_state"]))
    if isinstance(pp, dict):
        weighted_cats.append(("powerplay", SIGNAL_CATEGORY_WEIGHTS["powerplay"]))
    if conflicts:
        weighted_cats.append(("conflict", SIGNAL_CATEGORY_WEIGHTS["conflict"]))

    if not weighted_cats:
        return None

    chosen_cat = _weighted_choice(weighted_cats, rng)

    if chosen_cat == "bgs_state":
        chosen_entry = _weighted_choice([(e, float(e.get("weight", 1.0))) for e in bgs_states], rng)
        gctx = _make_bgs_context(chosen_entry, star_system)
        eng_prob = ENGAGEMENT_PROBS.get(gctx["category"], 0.40)
    elif chosen_cat == "powerplay":
        gctx = _make_powerplay_context(pp, star_system)
        eng_prob = ENGAGEMENT_PROBS["powerplay"]
    else:
        # Prefer conflict involving preferred_faction, otherwise prefer active over pending
        pref_low = str(preferred_faction or "").strip().lower()
        matching = [
            c for c in conflicts
            if pref_low and pref_low in {
                str((c.get("faction1") or {}).get("name") or "").strip().lower(),
                str((c.get("faction2") or {}).get("name") or "").strip().lower(),
            }
        ]
        pool = matching or [c for c in conflicts if str(c.get("status") or "").strip().lower() != "pending"] or conflicts
        idx = min(len(pool) - 1, int(float(rng()) * len(pool))) if len(pool) > 1 else 0
        gctx = _make_conflict_context(pool[idx], fac_allegs, preferred_faction, rng)
        eng_prob = ENGAGEMENT_PROBS["conflict_election" if gctx["category"] == "conflict_election" else "conflict_war"]

    if apply_engagement_roll and float(rng()) >= eng_prob:
        return None
    return gctx


def select_galactic_chatter_context(
    signals: Optional[Dict[str, Any]],
    *,
    preferred_faction: str = "",
    rng: Optional[Callable[[], float]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Selects the active galactic chatter directive (or None for normal ambient traffic).

    Rules:
    - Case A (CG in current system): 70% CG, 30% everything else (split 50/50 between
      secondary BGS/PP/Conflict pool and normal traffic when secondary signals exist).
    - Case B (No CG): pick category weighted 50 BGS / 30 Powerplay / 20 Conflict
      (re-normalized over available signals), then roll the category's engagement split.
    - Case C (No active signals): None.
    """
    if not isinstance(signals, dict):
        return None
    rand_fn = rng or random.random
    star_system = str(signals.get("star_system") or "").strip()
    cgs = list(signals.get("community_goals") or [])

    if cgs:
        if float(rand_fn()) < ENGAGEMENT_PROBS["community_goal"]:
            idx = min(len(cgs) - 1, int(float(rand_fn()) * len(cgs))) if len(cgs) > 1 else 0
            chosen_cg = cgs[idx]
            return {
                "kind": "community_goal",
                "category": "community_goal",
                "state_name": "Community Goal",
                "state_key": "community_goal",
                "faction_name": str(chosen_cg.get("station") or "Community Goal Command"),
                "allegiance": "Independent",
                "is_controlling": False,
                "influence_pct": 0.0,
                "is_pending": False,
                "pace": "natural",
                "distress_eligible": False,
                "cg_detail": chosen_cg,
                "goal": chosen_cg,
                "directive": _build_cg_directive(chosen_cg, star_system),
            }
        # Remaining 30%: split 50/50 between secondary BGS/PP/Conflict and normal traffic
        has_secondary = bool(signals.get("bgs_states") or signals.get("conflicts") or signals.get("powerplay"))
        if has_secondary and float(rand_fn()) < 0.50:
            return _pick_non_cg_signal(
                signals,
                preferred_faction=preferred_faction,
                rng=rand_fn,
                apply_engagement_roll=False,
            )
        return None

    return _pick_non_cg_signal(
        signals,
        preferred_faction=preferred_faction,
        rng=rand_fn,
        apply_engagement_roll=True,
    )


def synthesize_bgs_ship_candidate(
    galactic_ctx: Dict[str, Any],
    recent_roles: Optional[List[str]] = None,
    rng: Optional[Callable[[], float]] = None,
) -> Dict[str, Any]:
    """Synthesizes a state-matched NPC vessel for an active BGS/CG/PP/Conflict scenario."""
    rand_fn = rng or random.random
    kind = str(galactic_ctx.get("kind") or "")
    cat = str(galactic_ctx.get("category") or "")

    if kind == "conflict":
        detail = galactic_ctx.get("conflict_detail") or {}
        if detail.get("is_election"):
            pool_key = "conflict_election"
        else:
            mom = str(detail.get("momentum") or "tied")
            if mom == "pending":
                pool_key = "conflict_war_pending"
            elif mom in ("losing_badly", "losing"):
                pool_key = "conflict_war_losing"
            elif mom in ("winning_decisively", "winning"):
                pool_key = "conflict_war_winning"
            else:
                pool_key = "conflict_war_tied"
    elif kind == "community_goal":
        pool_key = "community_goal"
    elif kind == "powerplay":
        pool_key = "powerplay"
    elif cat in ("humanitarian_crisis", "collapse_chaos", "economic_social"):
        pool_key = cat
    else:
        pool_key = "economic_social"

    pool = list(_BGS_SHIP_POOLS.get(pool_key) or _BGS_SHIP_POOLS["economic_social"])
    recent_set = {str(r).strip().lower() for r in (recent_roles or []) if str(r).strip()}
    fresh = [item for item in pool if item[1].lower() not in recent_set]
    candidates = fresh if fresh else pool
    idx = min(len(candidates) - 1, int(float(rand_fn()) * len(candidates)))
    ship_type, role, topic_hint, is_wanted = candidates[idx]

    prefix = _SYNTH_CALLSIGN_PREFIXES[min(len(_SYNTH_CALLSIGN_PREFIXES) - 1, int(float(rand_fn()) * len(_SYNTH_CALLSIGN_PREFIXES)))]
    num = 10 + min(89, int(float(rand_fn()) * 90))
    faction = str(galactic_ctx.get("faction_name") or galactic_ctx.get("allegiance") or "Independent").strip()

    return {
        "pilot_name": f"{role} {prefix}-{num}",
        "ship_type": ship_type,
        "role": role,
        "topic_hint": topic_hint,
        "faction": faction,
        "allegiance": str(galactic_ctx.get("allegiance") or "Independent").strip(),
        "legal_status": "Wanted" if is_wanted else "Clean",
        "bounty": 0,
        "source": "synthesized_bgs",
    }


def _is_carrier_record(rec: Dict[str, Any]) -> bool:
    name = str(rec.get("name") or "").strip()
    ftype = str(rec.get("type") or "").strip().lower()
    if bool(rec.get("is_carrier")):
        return True
    if "carrier" in ftype or "squadroncarrier" in ftype or "fleetcarrier" in ftype:
        return True
    if _CARRIER_CALLSIGN_RE.match(name):
        return True
    return False


def pick_distress_facility(
    facility_records: List[Dict[str, Any]],
    galactic_ctx: Dict[str, Any],
    *,
    compromised_station_name: str = "",
    rng: Optional[Callable[[], float]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Selects a real, non-carrier system facility to broadcast a supercruise distress call.
    Prioritizes:
    1. Exact contested `stake` facility during active Wars / Civil Wars.
    2. Surface settlements during Humanitarian Crises (Famine, Outbreak, Drought, Blight,
       Natural Disaster) or Infrastructure Failure.
    3. Any valid non-carrier station/outpost/settlement otherwise.
    Never selects carriers or the currently compromised/raided settlement.
    """
    if not facility_records or not isinstance(galactic_ctx, dict):
        return None
    rand_fn = rng or random.random
    comp_low = str(compromised_station_name or "").strip().lower()

    eligible: List[Dict[str, Any]] = []
    for rec in facility_records:
        if not isinstance(rec, dict):
            continue
        name = str(rec.get("name") or "").strip()
        if not name:
            continue
        if comp_low and name.lower() == comp_low:
            continue
        if _is_carrier_record(rec):
            continue
        eligible.append(rec)

    if not eligible:
        return None

    kind = str(galactic_ctx.get("kind") or "")
    cat = str(galactic_ctx.get("category") or "")
    skey = str(galactic_ctx.get("state_key") or "").lower()

    # 1. Conflict stake match
    if kind == "conflict":
        detail = galactic_ctx.get("conflict_detail") or {}
        own_stake = str(detail.get("own_stake") or "").strip().lower()
        rival_stake = str(detail.get("rival_stake") or "").strip().lower()
        if own_stake:
            own_matches = [r for r in eligible if str(r.get("name") or "").strip().lower() == own_stake]
            if own_matches:
                return own_matches[0]
        if rival_stake:
            rival_matches = [r for r in eligible if str(r.get("name") or "").strip().lower() == rival_stake]
            if rival_matches:
                return rival_matches[0]

    # 2. Prefer settlements for humanitarian crises & infrastructure failure
    if cat == "humanitarian_crisis" or skey == "infrastructurefailure":
        settlements = [r for r in eligible if bool(r.get("is_settlement"))]
        if settlements:
            idx = min(len(settlements) - 1, int(float(rand_fn()) * len(settlements)))
            return settlements[idx]

    idx = min(len(eligible) - 1, int(float(rand_fn()) * len(eligible)))
    return eligible[idx]


def build_galactic_directive_clause(
    galactic_ctx: Optional[Dict[str, Any]],
    star_system: str = "",
) -> str:
    """Formats a concise, anti-fabrication prompt directive for any active galactic context."""
    if not isinstance(galactic_ctx, dict):
        return ""
    directive = str(galactic_ctx.get("directive") or "").strip()
    if not directive:
        return ""
    return (
        f"GALACTIC SITUATION ({star_system or 'this system'}): {directive} "
        "CRITICAL ACCURACY: NEVER invent fake coordinates, mission board listings, or specific credit payouts. "
    )


def build_supercruise_facility_distress_prompt(
    facility: Dict[str, Any],
    galactic_ctx: Dict[str, Any],
    system_ctx: Dict[str, Any],
    *,
    has_mail_slot: bool = False,
    is_surface: bool = False,
) -> str:
    """Builds an open-channel system-wide emergency broadcast prompt from a real system facility."""
    fac_name = str(facility.get("name") or "Local Facility").strip()
    fac_type = str(facility.get("type") or ("Settlement" if facility.get("is_settlement") else "Starport")).strip()
    sys_name = str(system_ctx.get("star_system") or "this system").strip()
    faction = str(galactic_ctx.get("faction_name") or system_ctx.get("allegiance") or "local authorities").strip()
    directive = build_galactic_directive_clause(galactic_ctx, sys_name)

    slot_rule = (
        ""
        if has_mail_slot
        else " This facility has exposed open exterior landing pads — NEVER mention a mail slot, mailslot, or enclosed docking corridor."
    )
    env_rule = (
        " ENVIRONMENT: This is a planetary surface facility."
        if is_surface
        else (
            " ENVIRONMENT: This is an ORBITAL SPACE FACILITY IN ZERO-ATMOSPHERE VACUUM (NOT on a planet). "
            "NEVER mention surface winds, crosswinds, weather, storms, dust, atmosphere, terrain, surface gravity, or planetary descent."
        )
    )
    cmdr_name = str(system_ctx.get("commander_name") or "").strip()
    cmdr_rule = (
        f"NEVER use or address the player by their Commander name ('{cmdr_name}' or 'Commander {cmdr_name}') in this open-channel broadcast. "
        if cmdr_name
        else ""
    )
    recent_lines = [str(l).strip() for l in (system_ctx.get("recent_radio_lines") or []) if str(l).strip()]
    avoid_radio = (
        f"Do NOT repeat or paraphrase any of these recent transmissions: {' | '.join(recent_lines[-6:])}. "
        if recent_lines
        else ""
    )

    return (
        f"Write ONE urgent, immersive 1-2 sentence OPEN-CHANNEL SUPERCRUISE EMERGENCY BROADCAST transmitted across {sys_name} "
        f"by {fac_name} ({fac_type}) on behalf of {faction}. "
        f"{directive}"
        f"Sound authentic, emotional, and in-universe — aimed at any passing independent pilots listening on open frequencies.{slot_rule}{env_rule} "
        f"{cmdr_rule}"
        f"{avoid_radio}"
        "NEVER use the term 'NPC' or 'NPCs'. Output ONLY the spoken emergency broadcast (no quotes or stage directions)."
    )


def build_comms_exchange_prompt(
    speaker_a: Dict[str, Any],
    speaker_b: Dict[str, Any],
    system_ctx: Dict[str, Any],
    galactic_ctx: Optional[Dict[str, Any]] = None,
    *,
    facility_rule: str = "",
    body_rule: str = "",
) -> str:
    """
    Builds a JSON-mode prompt generating a crisp 2-turn over-the-air radio exchange
    between `speaker_a` and `speaker_b`.
    """
    sys_name = str(system_ctx.get("star_system") or "this system").strip()
    a_name = str(speaker_a.get("label") or speaker_a.get("pilot_name") or "Pilot Alpha").strip()
    a_desc = str(speaker_a.get("desc") or speaker_a.get("ship_type") or "vessel").strip()
    a_fac = str(speaker_a.get("faction") or system_ctx.get("allegiance") or "Independent").strip()

    b_name = str(speaker_b.get("label") or speaker_b.get("pilot_name") or "Pilot Beta").strip()
    b_desc = str(speaker_b.get("desc") or speaker_b.get("ship_type") or "vessel").strip()
    b_fac = str(speaker_b.get("faction") or system_ctx.get("allegiance") or "Independent").strip()

    exchange_angle = str(speaker_b.get("exchange_angle") or "direct, realistic call-and-response over open comms").strip()
    directive = build_galactic_directive_clause(galactic_ctx, sys_name) if galactic_ctx else ""

    cmdr_name = str(system_ctx.get("commander_name") or "").strip()
    cmdr_rule = (
        f"NEVER use or impersonate the player's Commander name ('{cmdr_name}' or 'Commander {cmdr_name}') in either line. "
        if cmdr_name
        else ""
    )
    recent_lines = [str(l).strip() for l in (system_ctx.get("recent_radio_lines") or []) if str(l).strip()]
    avoid_radio = (
        f"Do NOT repeat or paraphrase any of these recent transmissions: {' | '.join(recent_lines[-6:])}. "
        if recent_lines
        else ""
    )

    return (
        f"Write a crisp, authentic TWO-WAY over-the-air radio exchange in Elite Dangerous system {sys_name} "
        f"between:\n"
        f"- Speaker 1: '{a_name}' ({a_desc}, {a_fac})\n"
        f"- Speaker 2: '{b_name}' ({b_desc}, {b_fac})\n"
        f"Dynamic: {exchange_angle}. "
        f"{directive}"
        f"{facility_rule} "
        f"{body_rule}"
        f"{cmdr_rule}"
        f"{avoid_radio}"
        "Keep EACH line concise (1 short sentence, max ~22 words each) so the back-and-forth feels snappy. "
        "NEVER use the term 'NPC' or 'NPCs'. "
        'Output ONLY valid JSON with these exact keys: {"line_1": "Speaker 1 dialogue", "line_2": "Speaker 2 reply"}.'
    )


def parse_comms_exchange_response(raw: str) -> Optional[Tuple[str, str]]:
    """
    Strictly parses a JSON two-way comms exchange response containing non-empty
    `line_1` and `line_2` strings. Returns None for plain text or malformed JSON.
    """
    txt = str(raw or "").strip()
    if not txt:
        return None
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", txt, flags=re.DOTALL).strip()
    try:
        parsed = json.loads(txt)
    except Exception:
        m = re.search(r"\{.*\}", txt, flags=re.DOTALL)
        if not m:
            return None
        try:
            parsed = json.loads(m.group(0))
        except Exception:
            return None
    if not isinstance(parsed, dict):
        return None
    line_1 = _trim_sentence(str(parsed.get("line_1") or ""))
    line_2 = _trim_sentence(str(parsed.get("line_2") or ""))
    if not line_1 or not line_2:
        return None
    return (line_1, line_2)
