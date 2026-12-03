"""
Soleneth - Proactive Briefing Engine
Evaluates user facts, dates, and interests against notification preferences
at session startup to synthesize personalized proactive spoken briefings.
"""

import asyncio
import datetime
import os
import random
import re
from typing import Dict, List, Optional, Any

from core.logger import get_logger
from core.user_memory import UserMemory

logger = get_logger("ProactiveEngine")


def _validate_month_day(month: int, day: int) -> Optional[tuple]:
    """Validates (month, day) against a leap-year calendar (allowing Feb 29, rejecting Feb 30 / month 13)."""
    try:
        datetime.date(2024, int(month), int(day))
        return int(month), int(day)
    except (ValueError, TypeError):
        return None


def parse_date_event(date_str: str) -> Optional[tuple]:
    """Extracts validated (month, day) from various date formats, returning None on invalid dates."""
    s = str(date_str or "").strip()
    if not s:
        return None
    m = re.match(r"^\d{4}[-/](\d{1,2})[-/](\d{1,2})$", s)
    if m:
        return _validate_month_day(int(m.group(1)), int(m.group(2)))
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})$", s)
    if m:
        return _validate_month_day(int(m.group(1)), int(m.group(2)))
    for fmt in ["%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"]:
        try:
            dt = datetime.datetime.strptime(s, fmt)
            return _validate_month_day(dt.month, dt.day)
        except ValueError:
            pass
    # Handle yearless month-day strings using a leap year (2024) to avoid Python 3.12+ deprecation warnings
    s_clean = s.rstrip(", ")
    for fmt in ["%B %d %Y", "%b %d %Y"]:
        try:
            dt = datetime.datetime.strptime(f"{s_clean} 2024", fmt)
            return _validate_month_day(dt.month, dt.day)
        except ValueError:
            pass
    return None


def days_until_annual_event(month: int, day: int, today: Optional[datetime.date] = None) -> int:
    """Calculates days remaining until the next annual occurrence of a date."""
    if _validate_month_day(month, day) is None:
        raise ValueError(f"Invalid annual event date: month={month}, day={day}")
    today = today or datetime.date.today()
    try:
        candidate = datetime.date(today.year, month, day)
    except ValueError:
        candidate = datetime.date(today.year, month, day - 1)

    delta = (candidate - today).days
    if delta < 0:
        try:
            candidate = datetime.date(today.year + 1, month, day)
        except ValueError:
            candidate = datetime.date(today.year + 1, month, day - 1)
        delta = (candidate - today).days
    return delta


class ProactiveEngine:
    """Evaluates stored user memory and triggers proactive alerts upon startup."""

    def __init__(self, memory: Optional[UserMemory] = None):
        self.memory = memory or UserMemory()

    def evaluate_candidates(self, today: Optional[datetime.date] = None) -> List[Dict[str, Any]]:
        """Scans active facts and preferences to identify any candidate proactive alerts."""
        today = today or datetime.date.today()
        prefs = {p["category"]: p for p in self.memory.get_preferences()}
        candidates = []

        # 1. Date-based alerts (Birthdays, Anniversaries, Deadlines)
        dates_pref = prefs.get("dates", {})
        if dates_pref.get("enabled", 1):
            lead_days = dates_pref.get("lead_time_days", 7)
            facts = self.memory.get_facts()

            for f in facts:
                in_date = (f.get("data_type") == "date") or (f.get("category") == "dates") or ("birthday" in f.get("key", "")) or ("anniversary" in f.get("key", ""))
                if not in_date:
                    continue

                val = f.get("value", "")
                parsed = parse_date_event(val)
                if not parsed:
                    continue

                month, day = parsed
                days_away = days_until_annual_event(month, day, today)

                if 0 <= days_away <= lead_days:
                    # Check if already mentioned today
                    if self.memory.has_prompt_fired_today(fact_id=f["id"]):
                        logger.info(f"[PROACTIVE] Skipping fact #{f['id']} ('{f['key']}'): already notified today.")
                        continue

                    # Human-readable event description
                    key_human = f["key"].replace("_", " ")
                    if days_away == 0:
                        timing = "is today"
                    elif days_away == 1:
                        timing = "is tomorrow"
                    else:
                        timing = f"is in {days_away} days"

                    candidates.append({
                        "type": "date",
                        "fact_id": f["id"],
                        "category": f['category'],
                        "key": f["key"],
                        "value": f['value'],
                        "days_away": days_away,
                        "timing_text": timing,
                        "description": f"{key_human} ({f['value']}) {timing}"
                    })

        # Sort candidates: closest events first
        candidates.sort(key=lambda c: c.get("days_away", 999))

        # 2. Connected OAuth Calendar & Unread Priority Inbox Check (only in live runtime, not unit tests)
        if not os.environ.get("SOLENETH_TESTING") and "unittest" not in os.sys.modules:
            try:
                from core.oauth_manager import get_oauth_manager
                oauth_mgr = get_oauth_manager()
                active_prov = oauth_mgr.resolve_provider("auto")
                if active_prov in ("google", "microsoft"):
                    cal_res = oauth_mgr.list_calendar_events(provider=active_prov, days_ahead=1, max_results=3)
                    for ev in cal_res.get("events", []):
                        ev_id = str(ev.get("id") or "").strip()
                        ev_summary = ev.get("summary") or "Calendar Event"
                        ev_start = ev.get("start") or "today"
                        dedup_key = f"oauth_calendar:{active_prov}:{ev_id or ev_summary}:{ev_start}"
                        if self.memory.has_prompt_fired_today(prompt_text=dedup_key):
                            logger.info(f"[PROACTIVE] Skipping OAuth calendar event '{ev_summary}': already notified today.")
                            continue
                        candidates.append({
                            "type": "oauth_calendar",
                            "fact_id": None,
                            "dedup_key": dedup_key,
                            "category": "calendar",
                            "key": ev_summary,
                            "value": ev_start,
                            "days_away": 0,
                            "timing_text": f"scheduled for {ev_start}",
                            "description": f"Upcoming calendar event '{ev_summary}' at {ev_start}",
                        })
            except Exception as e:
                logger.debug(f"[PROACTIVE] OAuth calendar check skipped: {e}")

        return candidates

    def _resolve_single_user_name(self, raw_name: Optional[str] = None) -> str:
        """Resolves a possibly multi-name/callsign string or memory into a single randomly chosen name."""
        name = (raw_name.strip() if raw_name else "") or self.memory.get_random_user_name(default="User")
        if ";" in name:
            names = [n.strip() for n in name.split(";") if n.strip()]
            return random.choice(names) if names else "User"
        return name

    def _generate_fallback_greeting(self, candidates: List[Dict[str, Any]], agent_name: str = "Soleneth", user_name: str = "Michael") -> str:
        """Generates a polite, natural fallback proactive briefing without LLM dependency."""
        resolved_name = self._resolve_single_user_name(user_name)
        if not candidates:
            return f"Hello {resolved_name}, {agent_name} is online and ready to assist."
        primary = candidates[0]
        desc = primary.get("description", "")
        key_human = primary.get("key", "").replace("_", " ")
        timing = primary.get("timing_text", "soon")
        return f"Good day {resolved_name}, this is {agent_name}. Just a heads up that your {key_human} {timing}."

    async def check_proactive_briefing(
        self,
        user_name: Optional[str] = None,
        genai_client = None,
        cortex_model: str = "gemini-3.8-flash",
        client = None,
        model_id: Optional[str] = None,
        agent_name: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Runs startup evaluation and synthesizes a proactive spoken greeting if candidates exist.
        Logs fired alert to prompt_history.
        """
        genai_client = client or genai_client
        cortex_model = model_id or cortex_model
        agent_name = agent_name or "Soleneth"
        user_name = self._resolve_single_user_name(user_name)

        # Offload SQLite + synchronous OAuth HTTP calendar checks off the asyncio event loop
        candidates = await asyncio.to_thread(self.evaluate_candidates)
        if not candidates:
            return None

        primary = candidates[0]
        desc = primary["description"]
        timing = primary.get("timing_text", "soon")
        key_human = primary["key"].replace("_", " ")

        greeting_text = ""
        # 1. If Gemini client is available, synthesize a warm personalized greeting
        if genai_client:
            try:
                from google.genai import types
                from core.model_discovery import build_thinking_config
                prompt = (
                    f"You are {agent_name}, {user_name}'s proactive AI desktop assistant. "
                    f"A calendar reminder was triggered: {desc}. "
                    f"Synthesize a warm, brief 1-2 sentence spoken greeting welcoming {user_name} "
                    f"and proactively mentioning this event conversationally. Ask if they need anything prepared."
                )
                gen_kwargs = {"temperature": 0.7, "max_output_tokens": 100}
                think_cfg = build_thinking_config(cortex_model, thinking_level="none")
                if think_cfg is not None:
                    gen_kwargs["thinking_config"] = think_cfg
                from core.api_telemetry import api_feature_context
                with api_feature_context("casual_chat", "proactive_briefing"):
                    resp = await genai_client.aio.models.generate_content(
                        model=cortex_model,
                        contents=prompt,
                        config=types.GenerateContentConfig(**gen_kwargs)
                    )
                if resp and resp.text:
                    greeting_text = resp.text.strip()
            except Exception as e:
                logger.warning(f"[PROACTIVE] LMM greeting synthesis failed: {e}")

        # Fallback greeting if offline or synthesis failed
        if not greeting_text:
            greeting_text = self._generate_fallback_greeting(candidates, agent_name=agent_name, user_name=user_name)

        # Record in prompt_history so it does not repeat today (including deterministic OAuth dedup key across restarts)
        self.memory.record_prompt(fact_id=primary.get("fact_id"), prompt_text=greeting_text)
        if primary.get("dedup_key"):
            self.memory.record_prompt(fact_id=None, prompt_text=str(primary["dedup_key"]))
        logger.info(f"[PROACTIVE] Briefing generated for {user_name}: '{greeting_text}'")

        return {
            "greeting_text": greeting_text,
            "candidate": primary,
            "total_candidates": len(candidates)
        }
