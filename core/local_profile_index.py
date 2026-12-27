"""
core/local_profile_index.py - 100% Game-Agnostic Automatic Local Profile Index

Silently indexes a game's local save/journal files in the background (driven
declaratively by `local_profile` in the game's `module.json`).

Two-tier design:
  1. Lean Baseline (~50-80 tokens): injected into Game Mode context so Soleneth
     always knows the player's identity, ranks, and allegiance in casual banter.
  2. Full Structured Collections (0ms cached, $0.00): queried on-demand via the
     `query_player_profile` tool whenever the player asks specific questions
     (e.g. "Where is my Python?", "How much Arsenic do I have?",
      "Is Felicity Farseer Grade 5?", "What's in my stored modules?").
"""

from __future__ import annotations

import glob
import json
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from core.logger import get_logger

logger = get_logger("LocalProfileIndex")


def _render_template(template: str, item: Dict[str, Any]) -> str:
    """Renders '{FieldA|FieldB}' placeholders cleanly, formatting large ints with commas."""
    def _repl(match: re.Match) -> str:
        for key in match.group(1).split("|"):
            k = key.strip()
            val = item.get(k)
            if val is not None and str(val).strip():
                if isinstance(val, int) and not isinstance(val, bool) and abs(val) >= 10000:
                    return f"{val:,}"
                if isinstance(val, float):
                    return f"{val:.1f}"
                return str(val).strip()
        return ""

    out = re.sub(r"\{([^}]+)\}", _repl, template)
    out = re.sub(r'\s*""', "", out)
    out = re.sub(r"\s*\(\s*\)", "", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out


class LocalProfileIndex:
    """
    Thread-safe, mtime-cached local save/journal indexer for any game module
    that declares a `local_profile` section in `module.json`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # game_id -> {"signature": (newest_path, newest_mtime, count), "events": dict}
        self._cache: Dict[str, Dict[str, Any]] = {}

    def _find_files(self, cfg: Dict[str, Any]) -> List[str]:
        raw_paths = cfg.get("paths") or []
        if isinstance(raw_paths, str):
            raw_paths = [raw_paths]
        matched: List[str] = []
        for pat in raw_paths:
            expanded = os.path.expandvars(os.path.expanduser(str(pat or "").strip()))
            if expanded:
                matched.extend(glob.glob(expanded))
        unique = list(dict.fromkeys(matched))
        unique.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0.0, reverse=True)
        max_files = max(1, min(200, int(cfg.get("max_files") or 50)))
        return unique[:max_files]

    def _collect_needed_events(self, cfg: Dict[str, Any]) -> List[str]:
        events: List[str] = []
        for ex in (cfg.get("baseline_extractors") or []):
            if isinstance(ex, dict) and ex.get("event"):
                events.append(str(ex["event"]).strip())
        for col in (cfg.get("collections") or {}).values():
            if not isinstance(col, dict):
                continue
            ev = col.get("event")
            if ev:
                events.append(str(ev).strip())
            for ev2 in (col.get("events") or []):
                if ev2:
                    events.append(str(ev2).strip())
        return list(dict.fromkeys(e for e in events if e))

    def _collect_merge_specs(self, cfg: Dict[str, Any]) -> Dict[str, Tuple[str, str]]:
        specs: Dict[str, Tuple[str, str]] = {}
        for col in (cfg.get("collections") or {}).values():
            if not isinstance(col, dict):
                continue
            ev = str(col.get("event") or "").strip()
            merge_key = str(col.get("merge_key") or "").strip()
            list_fields = col.get("list_fields") or []
            if ev and merge_key and isinstance(list_fields, list) and list_fields:
                primary_lf = str(list_fields[0]).strip()
                if primary_lf:
                    specs[ev] = (primary_lf, merge_key)
        return specs

    def _ensure_indexed(self, game_id: str, cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Returns latest event dict per event name, refreshing automatically when files change."""
        if not isinstance(cfg, dict):
            return {}
        files = self._find_files(cfg)
        if not files:
            return {}
        try:
            st = os.stat(files[0])
            sig = (files[0], round(st.st_mtime, 2), st.st_size, len(files))
        except Exception:
            sig = (files[0], 0.0, 0, len(files))

        with self._lock:
            cached = self._cache.get(game_id)
            if cached and cached.get("signature") == sig:
                return cached.get("events") or {}

        needed = set(self._collect_needed_events(cfg))
        merge_specs = self._collect_merge_specs(cfg)
        pending_deltas: Dict[str, Dict[str, Dict[str, Any]]] = {}
        source_type = str(cfg.get("source_type") or "jsonl_glob").strip().lower()
        found: Dict[str, Dict[str, Any]] = {}

        if source_type == "json_file":
            for fp in files:
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        obj = json.load(f)
                    if isinstance(obj, dict):
                        found["__root__"] = obj
                        break
                except Exception:
                    continue
        else:
            for fp in files:
                if needed and len(found) >= len(needed):
                    break
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        lines = f.readlines()
                except Exception:
                    continue
                for line in reversed(lines):
                    if needed and len(found) >= len(needed):
                        break
                    s = line.strip()
                    if not s or not s.startswith("{"):
                        continue
                    if needed and not any(f'"{ev}"' in s for ev in needed if ev not in found):
                        continue
                    try:
                        ev_obj = json.loads(s)
                    except Exception:
                        continue
                    if not isinstance(ev_obj, dict):
                        continue
                    ev_name = str(ev_obj.get("event") or "").strip()
                    if ev_name not in needed or ev_name in found:
                        continue
                    if ev_name in merge_specs:
                        list_field, merge_key = merge_specs[ev_name]
                        raw_list = ev_obj.get(list_field)
                        if isinstance(raw_list, list):
                            deltas = pending_deltas.get(ev_name) or {}
                            merged_list: List[Any] = []
                            seen_keys = set()
                            for base_item in raw_list:
                                if not isinstance(base_item, dict):
                                    merged_list.append(base_item)
                                    continue
                                raw_k = str(base_item.get(merge_key) or "").strip()
                                norm_k = raw_k.lower()
                                if norm_k and norm_k in deltas:
                                    merged_list.append({**base_item, **deltas[norm_k]})
                                    seen_keys.add(norm_k)
                                else:
                                    merged_list.append(dict(base_item))
                                    if norm_k:
                                        seen_keys.add(norm_k)
                            for norm_k, delta_item in deltas.items():
                                if norm_k not in seen_keys:
                                    merged_list.append(dict(delta_item))
                            found[ev_name] = {**ev_obj, list_field: merged_list}
                        else:
                            raw_k = str(ev_obj.get(merge_key) or "").strip()
                            if raw_k:
                                norm_k = raw_k.lower()
                                delta_rec = {
                                    k: v for k, v in ev_obj.items()
                                    if k not in ("event", "timestamp")
                                }
                                ev_deltas = pending_deltas.setdefault(ev_name, {})
                                if norm_k not in ev_deltas:
                                    ev_deltas[norm_k] = delta_rec
                                else:
                                    existing = ev_deltas[norm_k]
                                    for dk, dv in delta_rec.items():
                                        if dk not in existing:
                                            existing[dk] = dv
                        continue
                    found[ev_name] = ev_obj

            for ev_name, deltas in pending_deltas.items():
                if ev_name not in found and deltas:
                    list_field, _merge_key = merge_specs[ev_name]
                    found[ev_name] = {
                        "event": ev_name,
                        list_field: list(deltas.values()),
                        "_deltas_only": True,
                    }

        with self._lock:
            self._cache[game_id] = {"signature": sig, "events": found}
        return found

    def get_lean_baseline(self, game_id: str, cfg: Optional[Dict[str, Any]]) -> str:
        """
        Builds a compact (~50-80 token) player profile baseline for Game Mode prompt injection,
        plus a 1-line hint of full queryable collections available via `query_player_profile`.
        """
        if not isinstance(cfg, dict):
            return ""
        events = self._ensure_indexed(game_id, cfg)
        if not events:
            return ""

        lines: List[str] = []
        for ex in (cfg.get("baseline_extractors") or []):
            if not isinstance(ex, dict):
                continue
            ev_key = str(ex.get("event") or "__root__").strip()
            rec = events.get(ev_key)
            if not isinstance(rec, dict):
                continue
            label = str(ex.get("label") or ev_key).strip()

            rank_maps = ex.get("rank_maps")
            if isinstance(rank_maps, dict):
                parts: List[str] = []
                field_labels = ex.get("field_labels") or {}
                for rf, titles in rank_maps.items():
                    rval = rec.get(rf)
                    if isinstance(rval, int) and isinstance(titles, list) and 0 <= rval < len(titles):
                        rname = str(titles[rval]).strip()
                        if rname and rname.lower() not in (
                            "none", "harmless", "penniless", "aimless",
                            "helpless", "defenceless", "directionless",
                        ):
                            parts.append(f"{field_labels.get(rf, rf)}: {rname}")
                if parts:
                    lines.append(f"- {label}: " + ", ".join(parts))
                continue

            tmpl = str(ex.get("template") or "").strip()
            if tmpl:
                rendered = _render_template(tmpl, rec)
                if rendered:
                    lines.append(f"- {label}: {rendered}")

        # List queryable collections so the LLM knows exact categories it can look up on-demand
        collections = cfg.get("collections") or {}
        avail_cats = [str(k) for k in collections.keys()]
        if avail_cats:
            lines.append(
                f"- Full Local Profile Index (query via `query_player_profile` for exact untruncated details): "
                + ", ".join(avail_cats)
            )
        return "\n".join(lines)

    def _extract_collection_items(
        self,
        col_cfg: Dict[str, Any],
        events: Dict[str, Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Extracts normalized searchable item dicts from one declared collection."""
        out: List[Dict[str, Any]] = []
        ev_names = list(col_cfg.get("events") or [])
        if col_cfg.get("event"):
            ev_names.insert(0, str(col_cfg["event"]))

        for ev_name in ev_names:
            rec = events.get(str(ev_name).strip())
            if not isinstance(rec, dict):
                continue

            # Optional single-record item (e.g. LoadGame active ship or CarrierStats)
            if col_cfg.get("single_record_events") and ev_name in col_cfg["single_record_events"]:
                tmpl = str(col_cfg["single_record_events"][ev_name]).strip()
                txt = _render_template(tmpl, rec)
                if txt:
                    out.append({"text": txt, "raw": rec, "tag": ev_name})
                continue

            list_fields = col_cfg.get("list_fields") or []
            if list_fields:
                tmpl = str(col_cfg.get("item_template") or "{Name}").strip()
                parent_scalars = {
                    pk: pv
                    for pk, pv in rec.items()
                    if pk not in ("timestamp", "event")
                    and isinstance(pv, (str, int, float, bool))
                    and str(pv).strip()
                }
                for lf in list_fields:
                    arr = rec.get(lf)
                    if not isinstance(arr, list):
                        continue
                    is_remote_group = "remote" in str(lf).lower()
                    for item in arr:
                        if not isinstance(item, dict):
                            continue
                        enriched = dict(item)
                        enriched.setdefault("_group", lf)
                        if enriched.get("InTransit"):
                            enriched.setdefault("StarSystem", "In Transit")
                        elif not is_remote_group:
                            for pk, pv in parent_scalars.items():
                                if pk not in enriched or enriched[pk] in (None, ""):
                                    enriched[pk] = pv
                        # Flatten nested Engineering dict if present (e.g. Loadout modules)
                        eng = item.get("Engineering")
                        if isinstance(eng, dict):
                            bp = eng.get("BlueprintName") or ""
                            lvl = eng.get("Level")
                            exp = eng.get("ExperimentalEffect_Localised") or eng.get("ExperimentalEffect") or ""
                            eng_str = f"G{lvl} {bp}" if lvl is not None and bp else str(bp)
                            if exp:
                                eng_str = f"{eng_str} + {exp}".strip(" +")
                            enriched["EngineeringSummary"] = eng_str
                        txt = _render_template(tmpl, enriched)
                        if txt:
                            out.append({"text": txt, "raw": enriched, "tag": lf})
            elif col_cfg.get("template"):
                txt = _render_template(str(col_cfg["template"]), rec)
                if txt:
                    out.append({"text": txt, "raw": rec, "tag": ev_name})
            else:
                # Key-value summary (e.g. Reputation or Rank)
                parts = []
                for k, v in rec.items():
                    if k in ("timestamp", "event"):
                        continue
                    if isinstance(v, (str, int, float)):
                        parts.append(f"{k}: {v:.1f}" if isinstance(v, float) else f"{k}: {v}")
                if parts:
                    out.append({"text": ", ".join(parts), "raw": rec, "tag": ev_name})
        return out

    def query_profile(
        self,
        game_id: str,
        cfg: Optional[Dict[str, Any]],
        category: str = "overview",
        query: str = "",
        max_results: int = 40,
    ) -> Dict[str, Any]:
        """
        Queries the player's full untruncated local profile index by category and optional filter query.
        """
        if not isinstance(cfg, dict):
            return {"status": "unavailable", "message": "No local profile index configured for this game."}

        events = self._ensure_indexed(game_id, cfg)
        if not events:
            return {"status": "empty", "message": "No local game save/journal files found yet."}

        collections = cfg.get("collections") or {}
        cat_clean = str(category or "overview").strip().lower()
        q_clean = str(query or "").strip().lower()

        if cat_clean in ("overview", "summary", "profile"):
            baseline = self.get_lean_baseline(game_id, cfg)
            return {
                "status": "success",
                "category": "overview",
                "available_categories": list(collections.keys()),
                "results": baseline,
            }

        # Resolve category by exact name or declared aliases
        matched_cat = None
        if cat_clean in collections:
            matched_cat = cat_clean
        else:
            for cname, ccfg in collections.items():
                aliases = [str(a).strip().lower() for a in ((ccfg or {}).get("aliases") or [])]
                if cat_clean == cname.lower() or cat_clean in aliases:
                    matched_cat = cname
                    break

        # If category is "all" or unrecognized, search across ALL collections using query
        target_cats = [matched_cat] if matched_cat else list(collections.keys())
        matched_lines: List[str] = []
        total_items = 0

        q_words = [w for w in re.findall(r"[a-z0-9]+", q_clean) if len(w) >= 2]

        for cname in target_cats:
            ccfg = collections.get(cname)
            if not isinstance(ccfg, dict):
                continue
            items = self._extract_collection_items(ccfg, events)
            total_items += len(items)
            for it in items:
                txt = it["text"]
                low = txt.lower()
                if not q_clean or q_clean in low or (q_words and all(w in low for w in q_words)):
                    prefix = f"[{cname}] " if len(target_cats) > 1 else ""
                    matched_lines.append(f"- {prefix}{txt}")

        if not matched_lines:
            return {
                "status": "no_match",
                "category": matched_cat or cat_clean,
                "query": query,
                "total_indexed": total_items,
                "message": f"No entries matched '{query}' in {matched_cat or cat_clean} ({total_items} total indexed).",
            }

        limit = max(1, int(max_results or 40))
        capped = matched_lines[:limit]
        extra = f"\n...and {len(matched_lines) - len(capped)} more matching entries." if len(matched_lines) > len(capped) else ""
        return {
            "status": "success",
            "category": matched_cat or cat_clean,
            "query": query,
            "match_count": len(matched_lines),
            "total_indexed": total_items,
            "results": "\n".join(capped) + extra,
        }


# Singleton shared across GameManager and game_tools
_LOCAL_PROFILE_INDEX = LocalProfileIndex()


def get_local_profile_index() -> LocalProfileIndex:
    return _LOCAL_PROFILE_INDEX
