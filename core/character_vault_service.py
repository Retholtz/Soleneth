"""
core/character_vault_service.py - Character Vault & Cross-Genre Branching Service
Manages canonical character roots, crossover variant lineages, and genre-locked leveling.
"""
import os
import re
import json
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from core.logger import get_logger
from core.parsers.spell_registry import sanitize_parsed_spells, sanitize_character_weapons, is_junk_spell
from core.parsers.dnd5e_parser import clean_traits_and_headers, sanitize_inventory, normalize_spell_level

logger = get_logger("CharacterVault")


def _utc_now_iso() -> str:
    try:
        return datetime.now(timezone.utc).isoformat()
    except Exception:
        return datetime.utcnow().isoformat()

RULESET_FAMILIES = {
    # D&D 5E / Heroic Fantasy family
    "dnd_5e": "dnd_5e",
    "dnd": "dnd_5e",
    "5e": "dnd_5e",
    "d&d": "dnd_5e",
    "d&d 5e": "dnd_5e",
    "heroic_d20": "dnd_5e",
    "heroic_fantasy": "dnd_5e",
    "dungeons_and_dragons": "dnd_5e",

    # Pathfinder 2E family
    "pathfinder_2e": "pathfinder_2e",
    "pathfinder": "pathfinder_2e",
    "pathfinder_1e": "pathfinder_2e",
    "pathfinder_society": "pathfinder_2e",
    "pf2e": "pathfinder_2e",
    "pf1e": "pathfinder_2e",
    "paizo": "pathfinder_2e",

    # Cyberpunk family
    "cyberpunk": "cyberpunk",
    "cyberpunk_red": "cyberpunk",
    "cybernetic_action": "cyberpunk",

    # Call of Cthulhu / Investigative Horror
    "call_of_cthulhu": "call_of_cthulhu",
    "coc": "call_of_cthulhu",
    "investigative_d100": "call_of_cthulhu",
    "investigative_horror": "call_of_cthulhu",
    "cthulhu": "call_of_cthulhu",

    # Space Opera / Sci-Fi
    "space_opera": "space_opera",
    "sci_fi": "space_opera",

    # Narrative Clocks
    "narrative_clocks": "narrative_clocks",
    "blades_in_the_dark": "narrative_clocks",

    # Custom Sandbox
    "sandbox_custom": "sandbox_custom",
    "custom": "sandbox_custom",
}

RULESET_DISPLAY_LABELS = {
    "dnd_5e": "D&D 5E",
    "heroic_d20": "D&D 5E",
    "heroic_fantasy": "D&D 5E",
    "pathfinder_2e": "Pathfinder 2E",
    "cyberpunk": "Cyberpunk",
    "cybernetic_action": "Cyberpunk",
    "call_of_cthulhu": "Call of Cthulhu",
    "investigative_d100": "Call of Cthulhu",
    "space_opera": "Space Opera",
    "narrative_clocks": "Narrative Clocks",
    "sandbox_custom": "Custom Sandbox"
}


def normalize_ruleset_id(raw: Optional[str]) -> str:
    if not raw:
        return "generic"
    s = str(raw).lower().strip().replace(" ", "_").replace("-", "_")
    return RULESET_FAMILIES.get(s, s)


def get_ruleset_display_label(ruleset_id: Optional[str]) -> str:
    if not ruleset_id:
        return "Generic"
    norm = normalize_ruleset_id(ruleset_id)
    return RULESET_DISPLAY_LABELS.get(norm, norm.replace("_", " ").title())


def are_rulesets_compatible(ruleset_a: Optional[str], ruleset_b: Optional[str]) -> bool:
    """
    Returns True if two rulesets or genres belong to the same mechanics family
    (e.g. dnd_5e, heroic_d20, and heroic_fantasy are all D&D 5E compatible;
    cyberpunk and cybernetic_action are both Cyberpunk compatible).
    """
    if not ruleset_a or not ruleset_b:
        return True
    norm_a = normalize_ruleset_id(ruleset_a)
    norm_b = normalize_ruleset_id(ruleset_b)
    if norm_a == norm_b:
        return True
    fam_a = RULESET_FAMILIES.get(norm_a, norm_a)
    fam_b = RULESET_FAMILIES.get(norm_b, norm_b)
    return fam_a == fam_b


GENRE_DISPLAY_MAP = {
    "cybernetic_action": "Cyberpunk",
    "cyberpunk": "Cyberpunk",
    "heroic_fantasy": "Heroic Fantasy",
    "heroic_d20": "Heroic Fantasy",
    "dnd_5e": "Heroic Fantasy",
    "pathfinder_2e": "Heroic Fantasy",
    "investigative_d100": "Investigative Horror",
    "call_of_cthulhu": "Lovecraftian Horror",
    "space_opera": "Space Opera",
    "post_apoc": "Post-Apocalyptic",
    "narrative_clocks": "Narrative Clocks",
    "sandbox_custom": "Custom Sandbox"
}


class CharacterVaultService:
    def __init__(self, vault_dir: Optional[str] = None):
        from core.paths import user_data_path
        self.vault_dir = os.path.abspath(vault_dir or user_data_path("data", "vault", "characters"))
        os.makedirs(self.vault_dir, exist_ok=True)

    def _file_path(self, char_id: str, genre: Optional[str] = None) -> str:
        safe_id = re.sub(r'[^a-zA-Z0-9_-]', '_', char_id.lower())
        if genre:
            genre_dir = os.path.join(self.vault_dir, genre)
            os.makedirs(genre_dir, exist_ok=True)
            return os.path.join(genre_dir, f"{safe_id}.json")
        if os.path.exists(self.vault_dir):
            for root, dirs, files in os.walk(self.vault_dir):
                if f"{safe_id}.json" in files:
                    return os.path.join(root, f"{safe_id}.json")
        return os.path.join(self.vault_dir, f"{safe_id}.json")

    # --- Character Retrieval & Listing ---
    def get_character(self, char_id: str) -> Optional[Dict[str, Any]]:
        path = self._file_path(char_id)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if data and "spells" in data and isinstance(data["spells"], list):
                    if any(isinstance(s, str) and is_junk_spell(s) for s in data["spells"]):
                        data["spells"] = sanitize_parsed_spells(data["spells"])
                if data and "weapons" in data and isinstance(data["weapons"], list):
                    data["weapons"] = sanitize_character_weapons(data["weapons"], data.get("spells"))
                return data
        except Exception as e:
            logger.error(f"[VAULT] Failed reading character '{char_id}': {e}")
            return None

    def list_characters(self) -> List[Dict[str, Any]]:
        """Lists all characters in the vault, categorized by root and variants."""
        results = []
        if not os.path.exists(self.vault_dir):
            return results
        for root, dirs, files in os.walk(self.vault_dir):
            for fname in sorted(files):
                if fname.endswith(".json"):
                    fpath = os.path.join(root, fname)
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            data = json.load(f)
                            r_id = data.get("ruleset") or data.get("native_system") or data.get("native_genre", "dnd_5e")
                            results.append({
                                "id": data.get("id"),
                                "name": data.get("name"),
                                "level": data.get("level", 1),
                                "archetype": data.get("archetype", "Unknown"),
                                "ruleset": r_id,
                                "ruleset_label": data.get("ruleset_label") or get_ruleset_display_label(r_id),
                                "native_system": data.get("native_system") or r_id,
                                "native_genre": data.get("native_genre", "generic"),
                                "current_genre": data.get("current_genre", data.get("native_genre", "generic")),
                                "is_root": data.get("is_root", True),
                                "parent_id": data.get("parent_id"),
                                "variant_label": data.get("variant_label", "Canonical Root" if data.get("is_root", True) else "Crossover Variant"),
                                "inventory_count": len(data.get("inventory", []) or data.get("universal_core", {}).get("tagged_inventory", [])),
                                "quarantine_count": len(data.get("quarantined_stash", [])),
                                "updated_at": data.get("updated_at")
                            })
                    except Exception:
                        pass
        return sorted(results, key=lambda c: (not c.get("is_root", True), c.get("name", "")))

    # --- Cross-Genre Import & Branch Forking ---
    def import_to_campaign(
        self,
        char_id: str,
        target_genre: str,
        quarantine_unmatched: bool = True
    ) -> Dict[str, Any]:
        """
        Prepares a character for a campaign. If target_genre is compatible with the character's
        ruleset or native genre, imports directly without crossover adjudication.
        Otherwise, checks for an existing branch or forks a new crossover variant.
        """
        source_char = self.get_character(char_id)
        if not source_char:
            return {"status": "error", "message": f"Character '{char_id}' not found in vault."}

        native_genre = source_char.get("native_genre", "heroic_fantasy")
        char_ruleset = source_char.get("ruleset") or source_char.get("native_system") or native_genre

        # 1. Matching Ruleset or Genre: Use the canonical character directly
        if are_rulesets_compatible(char_ruleset, target_genre) or (native_genre == target_genre):
            label = get_ruleset_display_label(char_ruleset)
            return {
                "status": "success",
                "character": source_char,
                "is_crossover": False,
                "ruleset_match": True,
                "ruleset_label": label,
                "message": f"Loaded '{source_char['name']}' directly from native vault (Ruleset Match: {label})."
            }

        # 2. Cross-Genre: Locate existing branch or fork a new variant
        variant_id = f"{source_char['id']}_{target_genre}"
        existing_variant = self.get_character(variant_id)

        if existing_variant:
            return {
                "status": "success",
                "character": existing_variant,
                "is_crossover": True,
                "message": f"Loaded existing crossover variant: '{existing_variant['name']}'."
            }

        # Fork new crossover variant
        forked_payload = json.loads(json.dumps(source_char))  # Deep copy
        forked_payload["id"] = variant_id
        forked_payload["parent_id"] = source_char["id"]
        forked_payload["is_root"] = False
        forked_payload["current_genre"] = target_genre
        genre_label = GENRE_DISPLAY_MAP.get(target_genre.lower(), target_genre.replace('_', ' ').title())
        forked_payload["name"] = f"{source_char['name']} ({genre_label} Crossover)"
        forked_payload["variant_label"] = f"{genre_label} Crossover"

        # Apply Quarantine
        if quarantine_unmatched:
            active_inv = []
            stash = forked_payload.setdefault("quarantined_stash", [])
            for item in forked_payload.get("inventory", []):
                item_name = item.get("name", str(item)) if isinstance(item, dict) else str(item)
                item_genre = item.get("genre", native_genre) if isinstance(item, dict) else native_genre
                if item_genre != target_genre:
                    stash.append({
                        "name": item_name,
                        "original_genre": item_genre,
                        "quarantine_reason": f"Dormant: Not functional in {target_genre} setting."
                    })
                else:
                    active_inv.append(item)
            forked_payload["inventory"] = active_inv

        # Save new branch in vault
        self._save_character(forked_payload)
        logger.info(f"[VAULT] Forked crossover variant '{variant_id}' from root '{source_char['id']}'.")

        return {
            "status": "success",
            "character": forked_payload,
            "is_crossover": True,
            "message": f"Created new crossover branch: '{forked_payload['name']}'."
        }

    # --- Document & Campaign Imports into Vault ---
    def import_from_document(
        self,
        filename: str,
        content_bytes: bytes,
        ttrpg_service=None,
        ruleset_override: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Parses an uploaded document (PDF AcroForm, Gemini Multimodal OCR, JSON, text)
        and stores the extracted character(s) in the Vault as Canonical Root heroes.
        """
        parsed_characters: List[Dict[str, Any]] = []

        if ttrpg_service and hasattr(ttrpg_service, "_parse_character_from_document"):
            try:
                parsed_characters = ttrpg_service._parse_character_from_document(
                    filename=filename,
                    extracted_text="",
                    raw_bytes=content_bytes,
                    ruleset_override=ruleset_override
                )
            except Exception as e:
                logger.warning(f"[VAULT] Failed parsing document via TTRPGService: {e}")

        # Fallback if ttrpg_service was not provided or found nothing
        if not parsed_characters:
            if filename.lower().endswith(".json"):
                try:
                    data = json.loads(content_bytes.decode("utf-8", errors="replace"))
                    if isinstance(data, dict):
                        if "characters" in data and isinstance(data["characters"], dict):
                            parsed_characters.extend(data["characters"].values())
                        elif data.get("name"):
                            parsed_characters.append(data)
                except Exception as e:
                    logger.debug(f"[VAULT] JSON fallback parsing failed: {e}")

        if not parsed_characters:
            return {
                "status": "error",
                "message": f"Could not extract character sheet data from '{filename}'. Please ensure it is a valid fillable PDF, scanned sheet, or JSON character export."
            }

        saved_characters = []
        for ch in parsed_characters:
            c_name = ch.get("name") or "Adventurer"
            clean_id_name = re.sub(r'[^a-zA-Z0-9_]', '', c_name.lower().replace(" ", "_"))
            char_id = f"char_{clean_id_name}_root"

            # Determine ruleset
            assigned_ruleset = ruleset_override or ch.get("ruleset") or ch.get("native_system") or "unknown"
            sys_name = str(ch.get("system_name") or "").lower()

            if any(w in sys_name for w in ("pathfinder", "paizo", "pf1e", "pf2e")) or any(w in assigned_ruleset.lower() for w in ("pathfinder", "paizo", "pf1e", "pf2e")):
                assigned_ruleset = "pathfinder_2e"
            elif any(w in sys_name for w in ("cthulhu", "coc")) or any(w in assigned_ruleset.lower() for w in ("cthulhu", "coc")):
                assigned_ruleset = "call_of_cthulhu"
            elif any(w in sys_name for w in ("cyberpunk", "edgerunner")) or any(w in assigned_ruleset.lower() for w in ("cyber", "cyberpunk")):
                assigned_ruleset = "cyberpunk"
            elif any(w in sys_name for w in ("d&d", "dnd", "5e")) or any(w in assigned_ruleset.lower() for w in ("dnd", "5e")):
                assigned_ruleset = "dnd_5e"

            if assigned_ruleset in ("unknown", "agnostic"):
                attrs = ch.get("attributes") or ch.get("stats") or ch.get("ability_scores") or {}
                if not attrs:
                    attrs = {k: v for k, v in ch.items() if k in ("STR", "Strength", "DEX", "Dexterity", "CON", "Constitution", "INT", "Intelligence", "WIS", "Wisdom", "CHA", "Charisma", "REF", "TECH", "COOL", "BODY", "EMP", "SAN", "POW", "EDU")}
                lower_arch = (ch.get("archetype") or ch.get("character_class") or ch.get("class") or "").lower()
                feats_str = " ".join(ch.get("features_and_traits") or ch.get("features") or ch.get("cyberware") or []).lower()

                dnd_classes = ("fighter", "wizard", "rogue", "cleric", "paladin", "barbarian", "bard", "druid", "ranger", "sorcerer", "warlock", "monk", "elf", "dwarf", "halfling")
                cyber_roles = ("rockerboy", "solo", "netrunner", "tech", "medtech", "media", "exec", "lawman", "fixer", "nomad", "edgerunner")

                if any(k in attrs for k in ("CMB", "CMD")) or "ancestry" in ch or "class_dc" in ch or any(w in feats_str for w in ("pathfinder", "paizo", "class dc", "hero points", "ancestry feat", "skill feat", "trapfinding")) or "pathfinder" in lower_arch or "ancestry" in lower_arch:
                    assigned_ruleset = "pathfinder_2e"
                elif any(k in attrs for k in ("REF", "TECH", "COOL", "EMP", "BODY", "MOVE", "LUCK", "WILL")) or any(w in lower_arch for w in cyber_roles) or "cyber" in feats_str:
                    assigned_ruleset = "cyberpunk"
                elif any(k in attrs for k in ("SAN", "POW", "EDU", "Sanity")) or "investigator" in lower_arch or "sanity" in feats_str:
                    assigned_ruleset = "call_of_cthulhu"
                elif any(k in attrs for k in ("STR", "Strength", "DEX", "Dexterity", "CON", "Constitution", "Wisdom", "Charisma")) or any(w in lower_arch for w in dnd_classes) or "spell" in feats_str:
                    assigned_ruleset = "dnd_5e"

            if assigned_ruleset == "unknown":
                import base64
                return {
                    "status": "requires_ruleset_selection",
                    "message": f"Could not determine ruleset for '{c_name}'. Please select which tabletop system this character belongs to.",
                    "character": ch,
                    "filename": filename,
                    "base64_content": base64.b64encode(content_bytes).decode("utf-8")
                }

            if "cyber" in assigned_ruleset.lower():
                assigned_genre = "cybernetic_action"
                assigned_ruleset = "cyberpunk"
            elif "cthulhu" in assigned_ruleset.lower():
                assigned_genre = "modern_horror"
                assigned_ruleset = "call_of_cthulhu"
            elif "pathfinder" in assigned_ruleset.lower():
                assigned_genre = "heroic_fantasy"
                assigned_ruleset = "pathfinder_2e"
            elif "dnd" in assigned_ruleset.lower() or "5e" in assigned_ruleset.lower():
                assigned_genre = "heroic_fantasy"
                assigned_ruleset = "dnd_5e"
            else:
                assigned_genre = ch.get("native_genre") or "custom"
                assigned_ruleset = "agnostic"

            # Determine health with proper fallbacks and bounds clamping
            is_coc = "cthulhu" in assigned_ruleset.lower() or "coc" in assigned_ruleset.lower()
            max_hp = int(ch.get("max_health") or ch.get("max_hp") or ch.get("health") or (13 if is_coc else 20))
            cur_hp = int(ch.get("current_health") or ch.get("current_hp") or ch.get("health") or max_hp)
            cur_hp = max(0, min(max_hp, cur_hp))
            if is_coc:
                guard_ac = int(ch.get("dodge") or ch.get("guard") or ch.get("armor_class") or 40)
                guard_label = "Dodge Defense"
            else:
                guard_ac = int(ch.get("guard") or ch.get("armor_class") or ch.get("ac") or 10)
                guard_label = "Armor Defense"

            raw_vitals = ch.get("vitals")
            if raw_vitals and isinstance(raw_vitals, dict) and "health" in raw_vitals:
                v_max = max(1, int(raw_vitals["health"].get("max") or max_hp))
                v_cur = int(raw_vitals["health"].get("current") or cur_hp)
                raw_vitals["health"]["max"] = v_max
                raw_vitals["health"]["current"] = max(0, min(v_max, v_cur))
                final_vitals = raw_vitals
            else:
                final_vitals = {
                    "health": {"current": cur_hp, "max": max(1, max_hp), "label": "Health"},
                    "guard": {"current": guard_ac, "max": max(1, guard_ac), "label": guard_label}
                }

            feats = (
                ch.get("features_and_traits")
                or ch.get("traits_and_abilities")
                or ch.get("features")
                or ch.get("features_traits")
                or []
            )

            # Build Universal Character Core & Native System Data (Schema 2.0)
            from core.parsers.dnd5e_parser import clean_traits_and_headers, sanitize_inventory, normalize_spell_level
            feats = clean_traits_and_headers(feats)
            clean_arch = re.sub(r'[\(\[].*?[\)\]]', '', str(ch.get("archetype") or ch.get("class") or "Adventurer")).strip()
            ch["archetype"] = clean_arch
            ch["features_and_traits"] = feats
            ch["traits_and_abilities"] = feats

            u_core = ch.get("universal_core") or self._build_universal_core(ch)
            n_data = ch.get("native_system_data") or self._build_native_system_data(ch)
            if isinstance(u_core, dict):
                u_core["archetype"] = clean_arch
                u_core["tagged_traits"] = clean_traits_and_headers(u_core.get("tagged_traits", []))
                u_core["tagged_inventory"] = sanitize_inventory(u_core.get("tagged_inventory", []))
            if isinstance(n_data, dict):
                n_data["class_level"] = clean_arch
                n_data["features_and_traits"] = clean_traits_and_headers(n_data.get("features_and_traits", []))
                if "spells" in n_data and isinstance(n_data["spells"], list):
                    for sp in n_data["spells"]:
                        if isinstance(sp, dict):
                            sp["level"] = normalize_spell_level(sp.get("level"))
                has_slots = any(s.get("max", 0) > 0 for s in n_data.get("spell_slots", {}).values()) if isinstance(n_data.get("spell_slots"), dict) else False
                if not has_slots:
                    n_data["max_prepared_leveled_spells"] = 0

            calculated_lvl = int(ch.get("level") or 1)
            arch_check = str(clean_arch or ch.get("class_and_level") or "").strip()
            if "/" in arch_check:
                from core.parsers.dnd5e_parser import parse_multiclass_string
                m_entries = parse_multiclass_string(arch_check)
                if len(m_entries) > 1:
                    m_tot = sum(int(c.get("level", 1)) for c in m_entries)
                    if m_tot > 0:
                        calculated_lvl = max(calculated_lvl, m_tot)

            char_record = {
                "schema_version": ch.get("schema_version") or "2.1",
                "id": char_id,
                "parent_id": None,
                "is_root": True,
                "name": c_name,
                "variant_label": "Canonical Root",
                "player_name": ch.get("player_name") or "Player",
                "level": calculated_lvl,
                "experience_points": int(ch.get("experience_points") or 0),
                "archetype": clean_arch,
                "species": ch.get("species") or ch.get("race") or "",
                "background": ch.get("background") or "",
                "ruleset": assigned_ruleset,
                "ruleset_label": get_ruleset_display_label(assigned_ruleset),
                "native_genre": assigned_genre,
                "native_system": assigned_ruleset,
                "vitals": final_vitals,
                "attributes": ch.get("attributes") or {
                    "Might": 10,
                    "Agility": 10,
                    "Vigor": 10,
                    "Intellect": 10,
                    "Presence": 10
                },
                "armor_class": guard_ac,
                "speed": ch.get("speed") or "30 ft.",
                "hit_dice": ch.get("hit_dice") or "1d8",
                "saving_throws": ch.get("saving_throws") or {},
                "currency": ch.get("currency") or {"cp": 0, "sp": 0, "ep": 0, "gp": 0, "pp": 0},
                "weapons": sanitize_character_weapons(ch.get("weapons") or [], n_data.get("spells") or ch.get("spells") or []),
                "inventory": sanitize_inventory(ch.get("inventory") or []),
                "features_and_traits": feats,
                "traits_and_abilities": feats,
                "spellcasting_ability": ch.get("spellcasting_ability") or "",
                "spell_save_dc": ch.get("spell_save_dc") or "",
                "spell_attack_bonus": ch.get("spell_attack_bonus") or "",
                "passives": ch.get("passives") or {},
                "senses": ch.get("senses") or "",
                "defenses": ch.get("defenses") or ch.get("resistances") or "",
                "resistances": ch.get("resistances") or ch.get("defenses") or "",
                "initiative": ch.get("initiative") or "",
                "proficiencies": ch.get("proficiencies") or "",
                "proficiencies_armor": ch.get("proficiencies_armor") or "",
                "proficiencies_weapons": ch.get("proficiencies_weapons") or "",
                "proficiencies_tools": ch.get("proficiencies_tools") or "",
                "proficiencies_languages": ch.get("proficiencies_languages") or "",
                "prof_bonus": ch.get("prof_bonus") or "+2",
                "skills": ch.get("skills") or {},
                "quarantined_stash": ch.get("quarantined_stash") or [],
                "source_document": filename,
                "updated_at": _utc_now_iso(),
                "universal_core": u_core,
                "native_system_data": n_data
            }
            if "head_sp" in ch:
                char_record["head_sp"] = ch["head_sp"]
            if "body_sp" in ch:
                char_record["body_sp"] = ch["body_sp"]
            if "humanity" in ch:
                char_record["humanity"] = ch["humanity"]

            for rich_k in (
                "weight_carried", "encumbered", "push_drag_lift", "description",
                "gender", "age", "size", "height", "weight", "alignment", "faith", "skin", "eyes", "hair",
                "creature_type", "backstory", "additional_notes",
                "inspiration", "ability_save_dc", "attuned_magic_items",
                "is_pact_magic", "roleplay_anchors"
            ):
                if rich_k in ch and ch[rich_k] is not None:
                    char_record[rich_k] = ch[rich_k]

            # Preserve root-level custom_meters, spells, and spell_slots for UI and Schema 2.1 consumers
            if ch.get("custom_meters"):
                char_record["custom_meters"] = ch["custom_meters"]
            elif isinstance(n_data, dict) and n_data.get("custom_meters"):
                char_record["custom_meters"] = n_data["custom_meters"]
            if ch.get("spells"):
                char_record["spells"] = ch["spells"]
            elif isinstance(n_data, dict) and n_data.get("spells"):
                char_record["spells"] = n_data["spells"]
            if ch.get("spell_slots"):
                char_record["spell_slots"] = ch["spell_slots"]
            elif isinstance(n_data, dict) and n_data.get("spell_slots"):
                char_record["spell_slots"] = n_data["spell_slots"]
            if ch.get("max_prepared_leveled_spells") is not None:
                char_record["max_prepared_leveled_spells"] = ch["max_prepared_leveled_spells"]
            elif isinstance(n_data, dict) and n_data.get("max_prepared_leveled_spells") is not None:
                char_record["max_prepared_leveled_spells"] = n_data["max_prepared_leveled_spells"]

            # Strict Schema 2.1 Gatekeeper
            from core.schema.validator import validate_character_payload
            from core.schema.character_schema import CharacterDocument
            valid, errors, doc = validate_character_payload(char_record)
            if not valid:
                logger.warning(f"[VAULT] Character '{c_name}' failed Schema 2.1 validation: {errors}")
                CharacterDocument.model_validate(char_record)

            self._save_character(char_record)
            saved_characters.append(char_record)
            logger.info(f"[VAULT] Imported '{c_name}' into vault from document '{filename}' (Ruleset: {char_record['ruleset_label']}).")

        return {
            "status": "success",
            "characters": saved_characters,
            "count": len(saved_characters),
            "message": f"Successfully imported {len(saved_characters)} character(s) into vault from '{filename}'."
        }

    def _build_universal_core(self, ch: Dict[str, Any]) -> Dict[str, Any]:
        c_name = ch.get("name") or "Adventurer"
        genre = ch.get("native_genre") or "fantasy_d20"
        from core.parsers.dnd5e_parser import clean_traits_and_headers, sanitize_inventory
        feats = clean_traits_and_headers(ch.get("features_and_traits") or ch.get("traits_and_abilities") or ch.get("features") or [])
        tagged_traits = []
        for f in feats:
            if isinstance(f, dict):
                tagged_traits.append(f)
            else:
                parts = str(f).split(":", 1)
                t_name = parts[0].strip()
                t_desc = parts[1].strip() if len(parts) > 1 else str(f).strip()
                tagged_traits.append({"name": t_name, "description": t_desc, "genre": genre})
        tagged_traits = clean_traits_and_headers(tagged_traits)

        tagged_inv = []
        for item in (ch.get("inventory") or []):
            if isinstance(item, dict):
                inm = str(item.get("name") or "").strip()
                if "(" in inm and ")" not in inm:
                    item["name"] = inm + ")"
                tagged_inv.append(item)
            else:
                s_item = str(item).strip()
                if not s_item:
                    continue
                if "(" in s_item and ")" not in s_item:
                    s_item += ")"
                lower_i = s_item.lower()
                cat = "utility"
                if any(w in lower_i for w in ["sword", "dagger", "axe", "mace", "rapier", "blade"]):
                    cat = "melee_light"
                elif any(w in lower_i for w in ["bow", "crossbow", "sling"]):
                    cat = "ranged_light"
                elif any(w in lower_i for w in ["armor", "shield", "leather", "chain", "plate"]):
                    cat = "armor_light"
                elif any(w in lower_i for w in ["tool", "kit", "lockpick", "thieves"]):
                    cat = "utility_infil"
                tagged_inv.append({"name": s_item, "category": cat, "genre": genre, "status": "active"})

        raw_attrs = ch.get("attributes") or {}
        r_str = str(ch.get("ruleset") or ch.get("native_system") or "").lower()
        is_cyber = "cyber" in r_str or any(k in raw_attrs for k in ("REF", "TECH", "COOL", "BODY"))
        is_coc = "cthulhu" in r_str or "coc" in r_str or any(k in raw_attrs for k in ("SAN", "POW", "EDU", "SIZ"))

        if is_cyber:
            m_val = ch.get("Might") or raw_attrs.get("Might") or raw_attrs.get("BODY") or 6
            a_val = ch.get("Agility") or raw_attrs.get("Agility") or max(raw_attrs.get("REF", 6), raw_attrs.get("DEX", 6))
            v_val = ch.get("Vigor") or raw_attrs.get("Vigor") or raw_attrs.get("BODY") or 6
            i_val = ch.get("Intellect") or raw_attrs.get("Intellect") or raw_attrs.get("INT") or 6
            p_val = ch.get("Presence") or raw_attrs.get("Presence") or raw_attrs.get("COOL") or 6
            norm_attrs = {
                "might": min(100, max(10, int((m_val / 10.0) * 100))),
                "agility": min(100, max(10, int((a_val / 10.0) * 100))),
                "vigor": min(100, max(10, int((v_val / 10.0) * 100))),
                "intellect": min(100, max(10, int((i_val / 10.0) * 100))),
                "presence": min(100, max(10, int((p_val / 10.0) * 100)))
            }
        elif is_coc:
            m_val = int(raw_attrs.get("STR") or raw_attrs.get("Strength") or ch.get("Might") or 50)
            a_val = int(raw_attrs.get("DEX") or raw_attrs.get("Dexterity") or ch.get("Agility") or 50)
            v_val = int(raw_attrs.get("CON") or raw_attrs.get("Constitution") or ch.get("Vigor") or 50)
            i_val = int(raw_attrs.get("INT") or raw_attrs.get("Intelligence") or ch.get("Intellect") or 50)
            p_val = int(raw_attrs.get("POW") or raw_attrs.get("APP") or raw_attrs.get("Charisma") or ch.get("Presence") or 50)
            norm_attrs = {
                "might": min(100, max(10, m_val)),
                "agility": min(100, max(10, a_val)),
                "vigor": min(100, max(10, v_val)),
                "intellect": min(100, max(10, i_val)),
                "presence": min(100, max(10, p_val))
            }
        else:
            m_val = ch.get("Might") or raw_attrs.get("Might") or raw_attrs.get("Strength") or 10
            a_val = ch.get("Agility") or raw_attrs.get("Agility") or raw_attrs.get("Dexterity") or 10
            v_val = ch.get("Vigor") or raw_attrs.get("Vigor") or raw_attrs.get("Constitution") or 10
            i_val = ch.get("Intellect") or raw_attrs.get("Intellect") or raw_attrs.get("Intelligence") or 10
            p_val = ch.get("Presence") or raw_attrs.get("Presence") or raw_attrs.get("Charisma") or raw_attrs.get("Wisdom") or 10
            norm_attrs = {
                "might": min(100, max(10, int((m_val / 20.0) * 100))) if m_val <= 20 else min(100, m_val),
                "agility": min(100, max(10, int((a_val / 20.0) * 100))) if a_val <= 20 else min(100, a_val),
                "vigor": min(100, max(10, int((v_val / 20.0) * 100))) if v_val <= 20 else min(100, v_val),
                "intellect": min(100, max(10, int((i_val / 20.0) * 100))) if i_val <= 20 else min(100, i_val),
                "presence": min(100, max(10, int((p_val / 20.0) * 100))) if p_val <= 20 else min(100, p_val)
            }

        desc = ch.get("description") if isinstance(ch.get("description"), dict) else {}
        u_desc = ch.get("universal_core", {}).get("description") if isinstance(ch.get("universal_core"), dict) else {}
        n_desc = ch.get("native_system_data", {}).get("description") if isinstance(ch.get("native_system_data"), dict) else {}
        return {
            "name": c_name,
            "player_name": ch.get("player_name") or "Player",
            "archetype": re.sub(r'[\(\[].*?[\)\]]', '', str(ch.get("archetype") or ch.get("class") or "Adventurer")).strip(),
            "level": int(ch.get("level") or 1),
            "normalized_attributes": norm_attrs,
            "semantic_skills": ch.get("semantic_skills") or [],
            "tagged_inventory": sanitize_inventory(tagged_inv),
            "tagged_traits": tagged_traits,
            "backstory": ch.get("backstory") or "",
            "additional_notes": ch.get("additional_notes") or "",
            "roleplay_anchors": ch.get("roleplay_anchors") or (ch.get("universal_core", {}).get("roleplay_anchors") if isinstance(ch.get("universal_core"), dict) else {}),
            "custom_meters": ch.get("custom_meters") or (ch.get("universal_core", {}).get("custom_meters") if isinstance(ch.get("universal_core"), dict) else {}),
            "description": {
                "gender": ch.get("gender") or desc.get("gender") or u_desc.get("gender") or n_desc.get("gender") or "",
                "age": ch.get("age") or desc.get("age") or u_desc.get("age") or n_desc.get("age") or "",
                "size": ch.get("size") or desc.get("size") or u_desc.get("size") or n_desc.get("size") or "Medium",
                "height": ch.get("height") or desc.get("height") or u_desc.get("height") or n_desc.get("height") or "",
                "weight": ch.get("weight") or desc.get("weight") or u_desc.get("weight") or n_desc.get("weight") or "",
                "alignment": ch.get("alignment") or desc.get("alignment") or u_desc.get("alignment") or n_desc.get("alignment") or "",
                "faith": ch.get("faith") or desc.get("faith") or u_desc.get("faith") or n_desc.get("faith") or "",
                "skin": ch.get("skin") or desc.get("skin") or u_desc.get("skin") or n_desc.get("skin") or "",
                "eyes": ch.get("eyes") or desc.get("eyes") or u_desc.get("eyes") or n_desc.get("eyes") or "",
                "hair": ch.get("hair") or desc.get("hair") or u_desc.get("hair") or n_desc.get("hair") or "",
                "creature_type": ch.get("creature_type") or desc.get("creature_type") or u_desc.get("creature_type") or n_desc.get("creature_type") or "Humanoid",
            }
        }

    def _build_native_system_data(self, ch: Dict[str, Any]) -> Dict[str, Any]:
        ruleset = ch.get("ruleset") or ch.get("native_system") or "dnd_5e"
        is_coc = "cthulhu" in ruleset.lower() or "coc" in ruleset.lower()
        guard_val = ch.get("dodge") or ch.get("armor_class") or ch.get("guard") or (40 if is_coc else 14)
        vitals = ch.get("vitals") or {}
        hp_entry = vitals.get("health", {}) if isinstance(vitals, dict) else {}
        cur_hp = hp_entry.get("current") or ch.get("current_health") or ch.get("health") or (13 if is_coc else 20)
        max_hp = hp_entry.get("max") or ch.get("max_health") or (13 if is_coc else 20)

        feats = ch.get("features_and_traits") or ch.get("traits_and_abilities") or ch.get("features") or []
        raw_attrs = ch.get("attributes") or {}

        from core.parsers.dnd5e_parser import clean_traits_and_headers, sanitize_inventory, normalize_spell_level

        if is_coc:
            custom = ch.get("custom_meters") or {}
            san_cur = custom.get("sanity", {}).get("current", 50) if isinstance(custom.get("sanity"), dict) else (ch.get("sanity") or 50)
            luck_cur = custom.get("luck", {}).get("current", 50) if isinstance(custom.get("luck"), dict) else (ch.get("luck") or 50)
            mp_cur = custom.get("magic_points", {}).get("current", 10) if isinstance(custom.get("magic_points"), dict) else (ch.get("magic_points") or 10)
            move_val = custom.get("move_rate", {}).get("current", 8) if isinstance(custom.get("move_rate"), dict) else (ch.get("move_rate") or 8)

            return {
                "system_name": "call_of_cthulhu_7e",
                "occupation": ch.get("archetype") or ch.get("class") or "Investigator",
                "age": ch.get("age", 20),
                "sex": ch.get("sex", ""),
                "residence": ch.get("residence", ""),
                "birthplace": ch.get("birthplace", ""),
                "characteristics": {
                    "STR": int(raw_attrs.get("STR", 50)),
                    "CON": int(raw_attrs.get("CON", 50)),
                    "SIZ": int(raw_attrs.get("SIZ", 50)),
                    "DEX": int(raw_attrs.get("DEX", 50)),
                    "APP": int(raw_attrs.get("APP", 50)),
                    "INT": int(raw_attrs.get("INT", 50)),
                    "POW": int(raw_attrs.get("POW", 50)),
                    "EDU": int(raw_attrs.get("EDU", 50)),
                    "Move": move_val
                },
                "vitals": {
                    "hit_points": {"current": cur_hp, "max": max_hp},
                    "sanity": {"current": san_cur, "max": 99},
                    "luck": {"current": luck_cur, "max": 99},
                    "magic_points": {"current": mp_cur, "max": int(raw_attrs.get("POW", 50)) // 5}
                },
                "combat": {
                    "damage_bonus": ch.get("damage_bonus", "none"),
                    "build": ch.get("build", 0),
                    "dodge": int(ch.get("dodge") or int(raw_attrs.get("DEX", 40)) // 2)
                },
                "skills": ch.get("skills") or {},
                "weapons": sanitize_character_weapons(ch.get("weapons") or [], ch.get("spells") or []),
                "inventory": sanitize_inventory(ch.get("inventory") or []),
                "features_and_traits": feats,
                "backstory": ch.get("backstory_details") or {}
            }

        class_level_clean = re.sub(r'[\(\[].*?[\)\]]', '', str(ch.get("class_level") or ch.get("archetype") or ch.get("class") or "Adventurer")).strip()
        feats = clean_traits_and_headers(feats)
        spells_clean = []
        for s in (ch.get("spells") or []):
            if isinstance(s, dict):
                s["level"] = normalize_spell_level(s.get("level"))
                spells_clean.append(s)
            elif isinstance(s, str):
                spells_clean.append({"name": s, "level": 1, "prepared": False})
        slots = ch.get("spell_slots") or {}
        max_prep = ch.get("max_prepared_leveled_spells")
        has_slots = any(s.get("max", 0) > 0 for s in slots.values()) if isinstance(slots, dict) else False
        if not has_slots:
            max_prep = 0

        meters = ch.get("native_system_data", {}).get("custom_meters") or ch.get("custom_meters") or (ch.get("universal_core", {}).get("custom_meters") if isinstance(ch.get("universal_core"), dict) else {}) or {}
        if not meters or list(meters.keys()) == ["hit_dice"]:
            from core.parsers.dnd5e_parser import DnD5eParser
            feats_str = " ".join([str(f) for f in feats])
            c_lvl = int(ch.get("level") or 1)
            raw_c_mod = (raw_attrs.get("Charisma") or raw_attrs.get("CHA") or 10)
            c_mod = (int(raw_c_mod) - 10) // 2
            inferred_meters = DnD5eParser().extract_discrete_meters(feats_str, class_level_clean, c_lvl, 0, 0, c_mod)
            if inferred_meters:
                meters.update(inferred_meters)

        existing_nsd = ch.get("native_system_data") if isinstance(ch.get("native_system_data"), dict) else {}
        hit_dice_val = existing_nsd.get("hit_dice") if isinstance(existing_nsd.get("hit_dice"), dict) else {"current": int(ch.get("level") or 1), "max": int(ch.get("level") or 1), "die": str(ch.get("hit_dice") or "1d8")}
        skills_val = existing_nsd.get("skills") if isinstance(existing_nsd.get("skills"), dict) else (ch.get("skills") if isinstance(ch.get("skills"), dict) else {})
        prof_val = existing_nsd.get("proficiencies") if isinstance(existing_nsd.get("proficiencies"), dict) else (ch.get("proficiencies") if isinstance(ch.get("proficiencies"), dict) else {})
        ability_scores_val = raw_attrs or existing_nsd.get("ability_scores") or {"Might": 10, "Agility": 10, "Vigor": 10, "Intellect": 10, "Presence": 10}

        return {
            "system_name": ruleset,
            "class_level": class_level_clean,
            "armor_class": guard_val,
            "speed": ch.get("speed") or "30 ft.",
            "hit_points": {"current": cur_hp, "max": max_hp},
            "hit_dice": hit_dice_val,
            "ability_scores": ability_scores_val,
            "saving_throws": ch.get("saving_throws") or existing_nsd.get("saving_throws") or {},
            "skills": skills_val,
            "currency": ch.get("currency") or existing_nsd.get("currency") or {"cp": 0, "sp": 0, "ep": 0, "gp": 0, "pp": 0},
            "proficiencies": prof_val,
            "weapons": ch.get("weapons") or existing_nsd.get("weapons") or [],
            "features_and_traits": feats,
            "spells": spells_clean,
            "spellcasting_ability": ch.get("spellcasting_ability") or existing_nsd.get("spellcasting_ability") or "",
            "spell_save_dc": ch.get("spell_save_dc") or existing_nsd.get("spell_save_dc") or "",
            "spell_attack_bonus": ch.get("spell_attack_bonus") or existing_nsd.get("spell_attack_bonus") or "+0",
            "passives": ch.get("passives") or existing_nsd.get("passives") or {},
            "senses": ch.get("senses") or existing_nsd.get("senses") or "",
            "defenses": ch.get("defenses") or existing_nsd.get("defenses") or "",
            "resistances": ch.get("resistances") or existing_nsd.get("resistances") or "",
            "species": ch.get("species") or existing_nsd.get("species") or ch.get("race") or "Human",
            "background": ch.get("background") or existing_nsd.get("background") or "",
            "initiative_bonus": int(ch.get("initiative_bonus") or existing_nsd.get("initiative_bonus") or 0),
            "inspiration": bool(ch.get("inspiration", existing_nsd.get("inspiration", False))),
            "is_pact_magic": bool(ch.get("is_pact_magic", existing_nsd.get("is_pact_magic", False))),
            "ability_save_dc": ch.get("ability_save_dc") or existing_nsd.get("ability_save_dc") or ch.get("spell_save_dc") or 10,
            "attuned_magic_items": ch.get("attuned_magic_items") or existing_nsd.get("attuned_magic_items") or {"current": 0, "max": 3},
            "spell_slots": slots,
            "max_prepared_leveled_spells": max_prep if max_prep is not None else 0,
            "custom_meters": meters,
            "roleplay_anchors": ch.get("roleplay_anchors") or (ch.get("universal_core", {}).get("roleplay_anchors") if isinstance(ch.get("universal_core"), dict) else {}),
            "inventory": sanitize_inventory(ch.get("inventory") or ch.get("tagged_inventory") or []),
            "description": ch.get("description") or (ch.get("universal_core", {}).get("description") if isinstance(ch.get("universal_core"), dict) else {}),
            "weight_carried": ch.get("weight_carried") or "0 lb.",
            "encumbered": ch.get("encumbered") or "150 lb.",
            "push_drag_lift": ch.get("push_drag_lift") or "300 lb."
        }

    def import_from_campaign(
        self,
        character_data: Dict[str, Any],
        campaign_meta: Optional[Dict[str, Any]] = None,
        save_mode: str = "overwrite",
        branch_label: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Exports a character from a campaign party roster into the Character Vault.
        - If save_mode == 'overwrite': Updates/saves the Canonical Root hero (id: char_<name>_root).
        - If save_mode == 'branch': Preserves the Canonical Root hero intact and creates an
          evolved branch variant linked via parent_id to the root hero.
        """
        c_name = character_data.get("name") or "Adventurer"
        clean_id_name = re.sub(r'[^a-zA-Z0-9_]', '', c_name.lower().replace(" ", "_"))
        root_id = f"char_{clean_id_name}_root"

        camp_meta = campaign_meta or {}
        camp_id = camp_meta.get("campaign_id") or camp_meta.get("id") or "campaign"
        clean_camp = re.sub(r'[^a-zA-Z0-9_]', '', str(camp_id).lower().replace(" ", "_"))
        camp_title = (camp_meta.get("title") or camp_id or "Campaign").strip()
        ruleset = character_data.get("ruleset") or character_data.get("native_system") or camp_meta.get("system_preset") or camp_meta.get("ruleset") or "dnd_5e"
        genre = character_data.get("native_genre") or ("cybernetic_action" if "cyber" in ruleset.lower() else ("modern_horror" if "cthulhu" in ruleset.lower() else camp_meta.get("genre", "heroic_fantasy")))

        mode = (save_mode or "overwrite").lower().strip()
        existing_root = self.get_character(root_id)

        if mode == "branch":
            if not existing_root:
                # First ensure canonical root baseline exists in vault
                init_root = json.loads(json.dumps(character_data))
                init_root["schema_version"] = "2.1"
                init_root["id"] = root_id
                init_root["is_root"] = True
                init_root["parent_id"] = None
                init_root["variant_label"] = "Canonical Root"
                init_root["ruleset"] = ruleset
                init_root["ruleset_label"] = get_ruleset_display_label(ruleset)
                init_root["native_system"] = ruleset
                init_root["native_genre"] = genre
                init_root.setdefault("quarantined_stash", [])
                init_root["updated_at"] = _utc_now_iso()
                self._save_character(init_root)

            base_branch_id = f"char_{clean_id_name}_{clean_camp}"
            branch_id = base_branch_id
            cnt = 2
            while self.get_character(branch_id):
                branch_id = f"{base_branch_id}_{cnt}"
                cnt += 1

            char_record = json.loads(json.dumps(character_data))
            char_record["schema_version"] = "2.1"
            char_record["id"] = branch_id
            char_record["is_root"] = False
            char_record["parent_id"] = root_id
            char_record["variant_label"] = branch_label or f"{camp_title} Veteran"
            char_record["name"] = f"{c_name} ({char_record['variant_label']})"
        else:
            char_record = json.loads(json.dumps(character_data))
            char_record["schema_version"] = "2.1"
            char_record["id"] = root_id
            char_record["is_root"] = True
            char_record["parent_id"] = None
            char_record["variant_label"] = "Canonical Root"
            char_record["name"] = c_name

        char_record["ruleset"] = ruleset
        char_record["ruleset_label"] = get_ruleset_display_label(ruleset)
        char_record["native_system"] = ruleset
        char_record["native_genre"] = genre
        char_record.setdefault("quarantined_stash", [])
        char_record["updated_at"] = _utc_now_iso()

        arch_check = str(char_record.get("class_and_level") or char_record.get("archetype") or "").strip()
        if "/" in arch_check:
            from core.parsers.dnd5e_parser import parse_multiclass_string
            m_entries = parse_multiclass_string(arch_check)
            if len(m_entries) > 1:
                m_tot = sum(int(c.get("level", 1)) for c in m_entries)
                if m_tot > 0:
                    char_record["level"] = max(int(char_record.get("level") or 1), m_tot)

        is_coc = "cthulhu" in ruleset.lower() or "coc" in ruleset.lower()
        max_hp = int(character_data.get("max_health") or character_data.get("max_hp") or character_data.get("health") or (13 if is_coc else 20))
        cur_hp = int(character_data.get("current_health") or character_data.get("current_hp") or character_data.get("health") or max_hp)
        guard_val = int(character_data.get("dodge") or character_data.get("guard") or character_data.get("armor_class") or (40 if is_coc else 10))
        guard_label = "Dodge Defense" if is_coc else "Armor Defense"

        raw_vitals = char_record.get("vitals")
        if not raw_vitals or not isinstance(raw_vitals, dict) or "health" not in raw_vitals:
            char_record["vitals"] = {
                "health": {"current": cur_hp, "max": max(1, max_hp), "label": "Health"},
                "guard": {"current": guard_val, "max": max(1, guard_val), "label": guard_label}
            }
        else:
            if is_coc and raw_vitals.get("guard", {}).get("label") in ("Armor Defense", "AC", "Armor Class"):
                raw_vitals["guard"]["label"] = "Dodge Defense"
                if "dodge" in character_data:
                    raw_vitals["guard"]["current"] = int(character_data["dodge"])
                    raw_vitals["guard"]["max"] = int(character_data["dodge"])

        feats = (
            character_data.get("features_and_traits")
            or character_data.get("traits_and_abilities")
            or character_data.get("features")
            or character_data.get("features_traits")
            or []
        )
        char_record["features_and_traits"] = feats
        char_record["traits_and_abilities"] = feats
        if "spells" in char_record and isinstance(char_record["spells"], list):
            from core.parsers.spell_registry import sanitize_parsed_spells
            char_record["spells"] = sanitize_parsed_spells(char_record["spells"])
            max_prep = char_record.get("max_prepared_leveled_spells")
            if max_prep is None and isinstance(char_record.get("native_system_data"), dict):
                max_prep = char_record["native_system_data"].get("max_prepared_leveled_spells")
            if isinstance(max_prep, int) and max_prep >= 0:
                prep_count = sum(1 for s in char_record["spells"] if isinstance(s, dict) and not s.get("is_cantrip") and not s.get("is_always_prepared") and s.get("prepared"))
                if prep_count > max_prep:
                    kept = 0
                    for s in char_record["spells"]:
                        if isinstance(s, dict) and not s.get("is_cantrip") and not s.get("is_always_prepared"):
                            if kept < max_prep and s.get("prepared"):
                                kept += 1
                            else:
                                s["prepared"] = False
        if "weapons" in char_record and isinstance(char_record["weapons"], list):
            char_record["weapons"] = sanitize_character_weapons(char_record["weapons"], char_record.get("spells"))
        if "defenses" in character_data or "resistances" in character_data:
            char_record["defenses"] = character_data.get("defenses") or character_data.get("resistances") or ""
            char_record["resistances"] = character_data.get("resistances") or character_data.get("defenses") or ""

        if not char_record.get("level") or int(char_record.get("level") or 0) < 1:
            m_lvl = re.search(r"\b(\d+)\b", arch_check)
            char_record["level"] = max(1, min(30, int(m_lvl.group(1)))) if m_lvl else 1
        if not str(char_record.get("archetype") or "").strip():
            char_record["archetype"] = str(char_record.get("class_and_level") or char_record.get("class") or "Adventurer")
        if isinstance(char_record.get("inventory"), list):
            from core.parsers.dnd5e_parser import sanitize_inventory
            char_record["inventory"] = sanitize_inventory(char_record["inventory"])

        # Ensure universal_core & native_system_data exist for schema 2.1
        if "universal_core" not in char_record:
            char_record["universal_core"] = self._build_universal_core(char_record)
        if "native_system_data" not in char_record:
            char_record["native_system_data"] = self._build_native_system_data(char_record)

        self._save_character(char_record)
        is_root = char_record.get("is_root", True)
        if is_root:
            logger.info(f"[VAULT] Saved character '{c_name}' from campaign into Vault as Canonical Root (Ruleset: {char_record['ruleset_label']}).")
            msg = f"Saved '{c_name}' into the Character Vault as Canonical Root hero."
        else:
            logger.info(f"[VAULT] Saved character '{char_record['name']}' from campaign into Vault as branch '{char_record.get('variant_label')}' (parent: {char_record.get('parent_id')}).")
            msg = f"Created new Vault branch '{char_record['name']}' (preserving original Canonical Root)."

        return {
            "status": "success",
            "mode": mode,
            "character": char_record,
            "message": msg
        }

    # --- In-World Progression & Level-Up Engine ---
    def level_up_character(
        self,
        char_id: str,
        current_campaign_genre: str,
        level_increment: int = 1,
        stat_boosts: Optional[Dict[str, int]] = None,
        new_traits: Optional[List[Dict[str, str]]] = None
    ) -> Dict[str, Any]:
        """
        Levels up the character.
        If in their native genre, levels up the ROOT profile.
        If in a crossover branch, levels up ONLY the branch profile.
        """
        char = self.get_character(char_id)
        if not char:
            return {"status": "error", "message": f"Character '{char_id}' not found."}

        native_genre = char.get("native_genre")
        is_in_native_world = (native_genre == current_campaign_genre)

        old_level = char.get("level", 1)
        new_level = old_level + level_increment
        char["level"] = new_level

        # Apply attribute boosts
        if stat_boosts:
            attrs = char.setdefault("attributes", {})
            for attr, delta in stat_boosts.items():
                if attr in attrs:
                    attrs[attr] += delta
                else:
                    attrs[attr] = delta

        # Apply new abilities tagged with the acquisition genre
        if new_traits:
            traits = char.setdefault("traits_and_abilities", [])
            for t in new_traits:
                traits.append({
                    "name": t.get("name"),
                    "description": t.get("description", "Granted on level up."),
                    "genre": current_campaign_genre
                })

        char["updated_at"] = _utc_now_iso()
        self._save_character(char)

        target_type = "Canonical Root" if is_in_native_world else f"Crossover Variant ({current_campaign_genre})"
        logger.info(f"[VAULT] Leveled up '{char['name']}' to Level {new_level} [{target_type}].")

        return {
            "status": "success",
            "character_id": char["id"],
            "character_name": char["name"],
            "old_level": old_level,
            "new_level": new_level,
            "target_updated": target_type,
            "is_root_updated": is_in_native_world
        }

    def get_dnd_advancement_options(
        self,
        char_id: str,
        edition: str = "2024",
        target_class: Optional[str] = None,
        bypass_prereqs: bool = False,
    ) -> Dict[str, Any]:
        """Returns D&D 5e advancement & multiclass preview options for a Vault hero."""
        char = self.get_character(char_id)
        if not char:
            return {"status": "error", "message": f"Character '{char_id}' not found in Vault."}

        from core.compendiums.dnd_advancement import get_advancement_options

        ed = edition if str(edition).strip() in ("2014", "2024") else (char.get("ruleset_edition") or "2024")
        opts = get_advancement_options(
            char,
            edition=ed,
            target_class=target_class,
            bypass_prereqs=bypass_prereqs,
        )
        opts["source"] = "vault"
        opts["character_id"] = char["id"]
        return opts

    def apply_dnd_level_up(
        self,
        char_id: str,
        payload: Optional[Dict[str, Any]] = None,
        current_campaign_genre: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Applies guided D&D 5e advancement to a Vault character while preserving Root vs Crossover branch isolation.
        """
        char = self.get_character(char_id)
        if not char:
            return {"status": "error", "message": f"Character '{char_id}' not found in Vault."}

        from core.compendiums.dnd_advancement import apply_level_up

        res = apply_level_up(char, payload or {})
        if res.get("status") != "success":
            return res

        native_genre = char.get("native_genre")
        is_root = bool(char.get("is_root", True))
        if current_campaign_genre:
            is_in_native = are_rulesets_compatible(native_genre or "dnd_5e", current_campaign_genre)
        else:
            is_in_native = is_root

        char["updated_at"] = _utc_now_iso()
        self._save_character(char)

        target_type = "Canonical Root" if (is_root and is_in_native) else f"Crossover Variant ({char.get('current_genre') or current_campaign_genre or 'branch'})"
        res["target_updated"] = target_type
        res["is_root_updated"] = bool(is_root and is_in_native)
        logger.info(f"[VAULT] D&D Level-Up: '{char['name']}' -> {res['class_summary']} [{target_type}].")
        return res

    def adjudicate_item(
        self,
        char_id: str,
        item_name: str,
        resolution: str,
        target_genre: Optional[str] = None,
        transmuted_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Adjudicates an out-of-genre item during crossover import:
        - 'quarantine': moves item into quarantined_stash (dormant)
        - 'transmute': converts item into in-genre equivalent
        - 'relic': permits as finite-charge relic
        """
        char = self.get_character(char_id)
        if not char:
            return {"status": "error", "message": f"Character '{char_id}' not found."}

        inv = char.setdefault("inventory", [])
        stash = char.setdefault("quarantined_stash", [])
        wpns = char.setdefault("weapons", [])

        # Find in inventory or weapons (supports string or dict records)
        def _get_item_name(x: Any) -> str:
            if isinstance(x, dict):
                return str(x.get("name") or x.get("item") or "").strip()
            return str(x).strip()

        target_name_lower = str(item_name).strip().lower()

        found_idx = next((i for i, it in enumerate(inv) if _get_item_name(it).lower() == target_name_lower), None)
        item_data: Dict[str, Any]
        if found_idx is not None:
            raw_item = inv.pop(found_idx)
            item_data = raw_item if isinstance(raw_item, dict) else {"name": str(raw_item)}
        else:
            w_idx = next((i for i, w in enumerate(wpns) if _get_item_name(w).lower() == target_name_lower), None)
            if w_idx is not None:
                raw_w = wpns.pop(w_idx)
                item_data = raw_w if isinstance(raw_w, dict) else {"name": str(raw_w)}
            else:
                item_data = {"name": item_name}

        if resolution == "quarantine":
            stash.append({
                "name": item_data.get("name", item_name),
                "original_genre": item_data.get("genre", char.get("native_genre", "generic")),
                "quarantine_reason": f"Dormant: quarantined for {target_genre or char.get('current_genre', 'setting')}."
            })
        elif resolution == "transmute":
            new_name = transmuted_name or f"{item_name} (Transmuted)"
            inv.append({
                "name": new_name,
                "genre": target_genre or char.get("current_genre", "generic"),
                "status": "active",
                "transmuted_from": item_name
            })
        elif resolution == "relic":
            inv.append({
                "name": item_data.get("name", item_name),
                "genre": target_genre or char.get("current_genre", "generic"),
                "status": "active",
                "mode": "relic",
                "charges_remaining": item_data.get("charges_remaining", 10)
            })

        char["updated_at"] = _utc_now_iso()
        self._save_character(char)
        return {"status": "success", "character": char}

    def save_character(self, char_data: Dict[str, Any]) -> Dict[str, Any]:
        """Public method to save or upsert character data in the Character Vault."""
        # Gatekeeper check for raw input corruption
        from core.schema.character_schema import CharacterDocument
        from core.schema.validator import validate_character_payload

        if isinstance(char_data, dict):
            if "vitals" in char_data and (char_data["vitals"] is None or not isinstance(char_data["vitals"], dict)):
                CharacterDocument.model_validate(char_data)
            if "universal_core" in char_data and isinstance(char_data["universal_core"], dict):
                norm = char_data["universal_core"].get("normalized_attributes")
                if isinstance(norm, dict) and any(isinstance(v, (int, float)) and (v < 10 or v > 100) for v in norm.values()):
                    CharacterDocument.model_validate(char_data)

        char_id = char_data.get("id")
        existing = self.get_character(char_id) if char_id else None
        merged = json.loads(json.dumps(existing)) if existing else {
            "schema_version": "2.1",
            "is_root": True,
            "parent_id": None,
            "variant_label": "Canonical Root",
            "quarantined_stash": []
        }
        merged["schema_version"] = "2.1"

        # Merge new incoming data
        merged.update(char_data)
        arch_check = str(merged.get("class_and_level") or merged.get("archetype") or "").strip()
        if "/" in arch_check:
            from core.parsers.dnd5e_parser import parse_multiclass_string
            m_entries = parse_multiclass_string(arch_check)
            if len(m_entries) > 1:
                m_tot = sum(int(c.get("level", 1)) for c in m_entries)
                if m_tot > 0:
                    merged["level"] = max(int(merged.get("level") or 1), m_tot)
        for rich_k in (
            "weight_carried", "encumbered", "push_drag_lift", "description",
            "gender", "age", "size", "height", "weight", "alignment", "faith", "skin", "eyes", "hair",
            "creature_type", "backstory", "additional_notes",
            "inspiration", "ability_save_dc", "attuned_magic_items", "spell_slots",
            "max_prepared_leveled_spells", "is_pact_magic", "custom_meters", "roleplay_anchors"
        ):
            if rich_k in char_data and char_data[rich_k] is not None:
                merged[rich_k] = char_data[rich_k]

        desc_src = merged.get("description") if isinstance(merged.get("description"), dict) else {}
        merged["description"] = {
            "gender": merged.get("gender") or desc_src.get("gender") or "",
            "age": merged.get("age") or desc_src.get("age") or "",
            "size": merged.get("size") or desc_src.get("size") or "Medium",
            "height": merged.get("height") or desc_src.get("height") or "",
            "weight": merged.get("weight") or desc_src.get("weight") or "",
            "alignment": merged.get("alignment") or desc_src.get("alignment") or "",
            "faith": merged.get("faith") or desc_src.get("faith") or "",
            "skin": merged.get("skin") or desc_src.get("skin") or "",
            "eyes": merged.get("eyes") or desc_src.get("eyes") or "",
            "hair": merged.get("hair") or desc_src.get("hair") or "",
            "creature_type": merged.get("creature_type") or desc_src.get("creature_type") or "Humanoid"
        }
        if "spells" in merged and isinstance(merged["spells"], list):
            from core.parsers.spell_registry import sanitize_parsed_spells
            merged["spells"] = sanitize_parsed_spells(merged["spells"])
            max_prep = merged.get("max_prepared_leveled_spells")
            if max_prep is None and isinstance(merged.get("native_system_data"), dict):
                max_prep = merged["native_system_data"].get("max_prepared_leveled_spells")
            if isinstance(max_prep, int) and max_prep >= 0:
                prep_count = sum(1 for s in merged["spells"] if isinstance(s, dict) and not s.get("is_cantrip") and not s.get("is_always_prepared") and s.get("prepared"))
                if prep_count > max_prep:
                    kept = 0
                    for s in merged["spells"]:
                        if isinstance(s, dict) and not s.get("is_cantrip") and not s.get("is_always_prepared"):
                            if kept < max_prep and s.get("prepared"):
                                kept += 1
                            else:
                                s["prepared"] = False
        if "weapons" in merged and isinstance(merged["weapons"], list):
            merged["weapons"] = sanitize_character_weapons(merged["weapons"], merged.get("spells"))
        if "inventory" in merged and isinstance(merged["inventory"], list):
            clean_inv = []
            for item in merged["inventory"]:
                if isinstance(item, str):
                    s = item.strip()
                    if "(" in s and ")" not in s:
                        s += ")"
                    clean_inv.append(s)
                elif isinstance(item, dict):
                    inm = str(item.get("name") or "").strip()
                    if "(" in inm and ")" not in inm:
                        item["name"] = inm + ")"
                    clean_inv.append(item)
                else:
                    clean_inv.append(item)
            merged["inventory"] = clean_inv
        if not merged.get("id"):
            base_name = re.sub(r'[^a-zA-Z0-9_]', '', merged.get("name", "hero").lower())
            now_str = _utc_now_iso().replace('-', '').replace(':', '').replace('.', '')[:14]
            merged["id"] = f"char_{base_name}_{now_str}"

        # Ensure vitals structure is normalized
        ruleset = merged.get("ruleset") or merged.get("native_system") or "dnd_5e"
        is_coc = "cthulhu" in ruleset.lower() or "coc" in ruleset.lower()
        max_hp = int(merged.get("max_health") or merged.get("hp_max") or merged.get("health") or (13 if is_coc else 20))
        cur_hp = int(merged.get("current_health") or merged.get("hp_current") or max_hp)
        cur_hp = max(0, min(max_hp, cur_hp))

        if is_coc:
            guard_val = int(merged.get("dodge") or merged.get("guard") or merged.get("armor_class") or 40)
            guard_label = "Dodge Defense"
        else:
            guard_val = int(merged.get("guard") or merged.get("armor_class") or 10)
            guard_label = "Armor Defense"

        merged.setdefault("vitals", {})
        merged["vitals"]["health"] = {"current": cur_hp, "max": max(1, max_hp), "label": "Health"}
        merged["vitals"]["guard"] = {"current": guard_val, "max": max(1, guard_val), "label": guard_label}
        merged["armor_class"] = guard_val

        # Update ruleset label & genre
        ruleset = merged.get("ruleset") or merged.get("native_system") or "dnd_5e"
        merged["ruleset"] = ruleset
        merged["ruleset_label"] = get_ruleset_display_label(ruleset)
        merged["archetype"] = re.sub(r'[\(\[].*?[\)\]]', '', str(merged.get("archetype") or merged.get("class") or "Adventurer")).strip()
        if not merged.get("native_genre"):
            merged["native_genre"] = "cybernetic_action" if "cyber" in ruleset.lower() else ("modern_horror" if "cthulhu" in ruleset.lower() else "heroic_fantasy")

        from core.parsers.dnd5e_parser import clean_traits_and_headers, sanitize_inventory
        merged["inventory"] = sanitize_inventory(merged.get("inventory") or [])
        if "features_and_traits" in merged:
            merged["features_and_traits"] = clean_traits_and_headers(merged["features_and_traits"])
        if "traits_and_abilities" in merged:
            merged["traits_and_abilities"] = clean_traits_and_headers(merged["traits_and_abilities"])

        merged["level"] = int(merged.get("level") or 1)
        merged["archetype"] = merged.get("archetype") or "Adventurer"
        merged["species"] = merged.get("species") or "Human"
        merged["background"] = merged.get("background") or ""
        merged["attributes"] = merged.get("attributes") or {
            "Might": 10,
            "Agility": 10,
            "Vigor": 10,
            "Intellect": 10,
            "Presence": 10
        }
        merged["hit_dice"] = merged.get("hit_dice") or "1d8"
        merged["saving_throws"] = merged.get("saving_throws") or {}
        merged["currency"] = merged.get("currency") or {"cp": 0, "sp": 0, "ep": 0, "gp": 0, "pp": 0}
        merged["weapons"] = sanitize_character_weapons(merged.get("weapons") or [], merged.get("spells"))

        # Rebuild Universal Core and Native System Data (Schema 2.1)
        merged["universal_core"] = self._build_universal_core(merged)
        merged["native_system_data"] = self._build_native_system_data(merged)

        # Gatekeeper validation
        valid, errors, doc = validate_character_payload(merged)
        if not valid:
            logger.warning("[VAULT] Character payload failed Schema 2.1 validation: %s", errors)
            CharacterDocument.model_validate(merged)

        # Preserve root-level custom_meters, spells, and spell_slots for UI and Schema 2.1 consumers
        if not merged.get("custom_meters") and isinstance(merged.get("native_system_data"), dict) and merged["native_system_data"].get("custom_meters"):
            merged["custom_meters"] = merged["native_system_data"]["custom_meters"]
        if not merged.get("spells") and isinstance(merged.get("native_system_data"), dict) and merged["native_system_data"].get("spells"):
            merged["spells"] = merged["native_system_data"]["spells"]
        if not merged.get("spell_slots") and isinstance(merged.get("native_system_data"), dict) and merged["native_system_data"].get("spell_slots"):
            merged["spell_slots"] = merged["native_system_data"]["spell_slots"]
        if merged.get("max_prepared_leveled_spells") is None and isinstance(merged.get("native_system_data"), dict) and merged["native_system_data"].get("max_prepared_leveled_spells") is not None:
            merged["max_prepared_leveled_spells"] = merged["native_system_data"]["max_prepared_leveled_spells"]

        merged["updated_at"] = _utc_now_iso()

        self._save_character(merged)
        logger.info(f"[VAULT] Saved/updated character '{merged.get('name')}' ({merged['id']}) in Character Vault.")
        return {"status": "success", "character": merged}

    def delete_character(self, char_id: str) -> bool:
        """Deletes character file from the vault."""
        path = self._file_path(char_id)
        if os.path.exists(path):
            os.remove(path)
            logger.info(f"[VAULT] Deleted character '{char_id}'.")
            return True
        return False

    def get_lineage(self, char_id: str) -> Dict[str, Any]:
        """Returns the root character and all child crossover variants."""
        char = self.get_character(char_id)
        if not char:
            return {"status": "error", "message": "Character not found"}

        root_id = char["id"] if char.get("is_root", True) else char.get("parent_id", char["id"])
        root = self.get_character(root_id) or char

        variants = []
        for c in self.list_characters():
            if c.get("parent_id") == root_id:
                variants.append(c)

        return {
            "status": "success",
            "root": root,
            "variants": variants
        }

    def _save_character(self, char_data: Dict[str, Any]):
        genre = char_data.get("native_genre") or char_data.get("current_genre")
        path = self._file_path(char_data["id"], genre=genre)
        old_path = self._file_path(char_data["id"])
        if old_path and os.path.exists(old_path) and os.path.abspath(old_path) != os.path.abspath(path):
            try:
                os.remove(old_path)
            except Exception as e_rm:
                logger.debug(f"[VAULT] Could not remove old file location '{old_path}': {e_rm}")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(char_data, f, indent=2)
