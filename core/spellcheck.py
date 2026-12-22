"""
Soleneth - Windows Native Spell Checking Service
Uses the built-in Windows Spell Checking API (MsSpellCheck / ISpellChecker) via comtypes
on a single dedicated STA/MTA COM worker thread so pywebview RPC calls never hit
RPC_E_WRONG_THREAD or CO_E_NOTINITIALIZED errors and never block the WinForms UI thread.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from ctypes import POINTER, byref, c_int, c_ulong, c_void_p, c_wchar_p
from typing import Any, Dict, List, Optional

from core.logger import get_logger

logger = get_logger("SpellCheck")

_CLSID_SPELL_CHECKER_FACTORY_STR = "{7AB36653-1796-484B-BDFA-E74F1DB7C1DC}"
_MAX_WORD_LENGTH = 80


def _read_and_free_cotaskmem_wstr(ptr: int) -> str:
    """Reads a UTF-16 COM string pointer and frees it with CoTaskMemFree."""
    if not ptr:
        return ""
    try:
        return ctypes.wstring_at(ptr) or ""
    finally:
        try:
            ctypes.windll.ole32.CoTaskMemFree(c_void_p(ptr))
        except Exception:
            pass


def _get_default_locale_tag() -> str:
    """Returns the user's Windows default BCP-47 locale tag, falling back to en-US."""
    if sys.platform != "win32":
        return "en-US"
    try:
        buf = ctypes.create_unicode_buffer(85)
        length = ctypes.windll.kernel32.GetUserDefaultLocaleName(buf, len(buf))
        if length > 0 and buf.value:
            return buf.value
    except Exception:
        pass
    return "en-US"


def _define_com_interfaces():
    """Lazily defines Windows MsSpellCheck COM interfaces (Windows only)."""
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class IEnumString(IUnknown):
        _iid_ = GUID("{00000101-0000-0000-C000-000000000046}")
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "Next",
                (["in"], c_ulong, "celt"),
                (["out"], POINTER(c_void_p), "rgelt"),
                (["out"], POINTER(c_ulong), "pceltFetched"),
            ),
            COMMETHOD([], HRESULT, "Skip", (["in"], c_ulong, "celt")),
            COMMETHOD([], HRESULT, "Reset"),
            COMMETHOD(
                [],
                HRESULT,
                "Clone",
                (["out"], POINTER(POINTER(IUnknown)), "ppenum"),
            ),
        ]

    class ISpellingError(IUnknown):
        _iid_ = GUID("{B7C82D61-FBE8-4B47-9B27-6C0D2E0DE0A3}")
        _methods_ = [
            COMMETHOD(
                ["propget"],
                HRESULT,
                "StartIndex",
                (["out", "retval"], POINTER(c_ulong), "value"),
            ),
            COMMETHOD(
                ["propget"],
                HRESULT,
                "Length",
                (["out", "retval"], POINTER(c_ulong), "value"),
            ),
            COMMETHOD(
                ["propget"],
                HRESULT,
                "CorrectiveAction",
                (["out", "retval"], POINTER(c_int), "value"),
            ),
            COMMETHOD(
                ["propget"],
                HRESULT,
                "Replacement",
                (["out", "retval"], POINTER(c_void_p), "value"),
            ),
        ]

    class IEnumSpellingError(IUnknown):
        _iid_ = GUID("{803E3BD4-2828-4410-8290-418D1D73C762}")
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "Next",
                (["out", "retval"], POINTER(POINTER(ISpellingError)), "value"),
            ),
        ]

    class ISpellChecker(IUnknown):
        _iid_ = GUID("{B6FD0B71-E2BC-4653-8D05-F197E412770B}")
        _methods_ = [
            COMMETHOD(
                ["propget"],
                HRESULT,
                "LanguageTag",
                (["out", "retval"], POINTER(c_void_p), "value"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "Check",
                (["in"], c_wchar_p, "text"),
                (["out", "retval"], POINTER(POINTER(IEnumSpellingError)), "value"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "Suggest",
                (["in"], c_wchar_p, "word"),
                (["out", "retval"], POINTER(POINTER(IEnumString)), "value"),
            ),
            COMMETHOD([], HRESULT, "Add", (["in"], c_wchar_p, "word")),
            COMMETHOD([], HRESULT, "Ignore", (["in"], c_wchar_p, "word")),
            COMMETHOD(
                [],
                HRESULT,
                "AutoCorrect",
                (["in"], c_wchar_p, "from"),
                (["in"], c_wchar_p, "to"),
            ),
        ]

    class ISpellCheckerFactory(IUnknown):
        _iid_ = GUID("{8E018A9D-2415-4677-BF08-794EA61F94BB}")
        _methods_ = [
            COMMETHOD(
                ["propget"],
                HRESULT,
                "SupportedLanguages",
                (["out", "retval"], POINTER(POINTER(IEnumString)), "value"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "IsSupported",
                (["in"], c_wchar_p, "languageTag"),
                (["out", "retval"], POINTER(c_int), "value"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "CreateSpellChecker",
                (["in"], c_wchar_p, "languageTag"),
                (["out", "retval"], POINTER(POINTER(ISpellChecker)), "value"),
            ),
        ]

    return comtypes, GUID, ISpellCheckerFactory


def _read_enum_strings(enum_obj: Any, limit: int) -> List[str]:
    """Safely extracts up to `limit` strings from an IEnumString COM object, freeing memory."""
    results: List[str] = []
    if not enum_obj:
        return results
    for _ in range(limit):
        try:
            ptr, fetched = enum_obj.Next(1)
            if not fetched or not ptr:
                break
            text = _read_and_free_cotaskmem_wstr(ptr)
            if text:
                results.append(text)
        except Exception:
            break
    return results


def _sanitize_word(word: Any) -> str:
    if not isinstance(word, str):
        return ""
    return word.strip()


def _is_checkable_word(clean: str) -> bool:
    if not clean or len(clean) > _MAX_WORD_LENGTH:
        return False
    return any(ch.isalpha() for ch in clean)


class SpellCheckService:
    """Thread-safe wrapper around Windows ISpellChecker pinned to one dedicated COM worker thread."""

    def __init__(self) -> None:
        self._executor: Optional[ThreadPoolExecutor] = None
        self._init_lock = threading.Lock()
        self._com_initialized = False
        self._checker: Any = None
        self._language_tag: str = ""
        self._unavailable_reason: Optional[str] = None

    def _get_executor(self) -> ThreadPoolExecutor:
        with self._init_lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix="SpellCheck",
                )
            return self._executor

    def _ensure_checker_on_worker(self) -> Any:
        """Initializes COM and caches ISpellChecker on the dedicated worker thread."""
        if self._checker is not None:
            return self._checker
        if self._unavailable_reason is not None:
            return None
        if sys.platform != "win32":
            self._unavailable_reason = "Spellcheck API is only supported on Windows."
            return None

        try:
            comtypes, GUID, ISpellCheckerFactory = _define_com_interfaces()
            if not self._com_initialized:
                comtypes.CoInitialize()
                self._com_initialized = True

            factory = comtypes.CoCreateInstance(
                GUID(_CLSID_SPELL_CHECKER_FACTORY_STR),
                interface=ISpellCheckerFactory,
            )

            chosen_lang = ""
            preferred = _get_default_locale_tag()
            candidates = [preferred]
            if preferred.lower() != "en-us":
                candidates.append("en-US")

            for cand in candidates:
                try:
                    if cand and int(factory.IsSupported(cand)):
                        chosen_lang = cand
                        break
                except Exception:
                    continue

            if not chosen_lang:
                try:
                    supported = _read_enum_strings(factory.SupportedLanguages, 32)
                    if supported:
                        chosen_lang = supported[0]
                except Exception:
                    pass

            if not chosen_lang:
                self._unavailable_reason = "No supported spellcheck languages available."
                logger.warning("[SPELLCHECK] %s", self._unavailable_reason)
                return None

            checker = factory.CreateSpellChecker(chosen_lang)
            self._checker = checker
            self._language_tag = chosen_lang
            logger.info("[SPELLCHECK] Initialized Windows ISpellChecker for '%s'.", chosen_lang)
            return checker
        except Exception as exc:
            self._unavailable_reason = str(exc)
            logger.warning("[SPELLCHECK] Could not initialize Windows ISpellChecker: %s", exc)
            return None

    def _check_and_suggest_impl(self, clean: str, max_suggestions: int) -> Dict[str, Any]:
        checker = self._ensure_checker_on_worker()
        if checker is None:
            return {
                "word": clean,
                "misspelled": False,
                "suggestions": [],
                "available": False,
            }

        try:
            errs = checker.Check(clean)
            err = errs.Next() if errs else None
            if not err:
                return {
                    "word": clean,
                    "misspelled": False,
                    "suggestions": [],
                    "available": True,
                }

            suggestions: List[str] = []
            seen = {clean}

            try:
                repl_ptr = err.Replacement
                if repl_ptr:
                    repl = _read_and_free_cotaskmem_wstr(repl_ptr)
                    if repl and repl not in seen:
                        suggestions.append(repl)
                        seen.add(repl)
            except Exception:
                pass

            try:
                enum = checker.Suggest(clean)
                # Request extra raw items in case duplicates or exact matches are skipped
                for cand in _read_enum_strings(enum, max(16, max_suggestions * 2)):
                    if cand and cand not in seen:
                        suggestions.append(cand)
                        seen.add(cand)
                        if len(suggestions) >= max_suggestions:
                            break
            except Exception as exc:
                logger.debug("[SPELLCHECK] Suggest failed for '%s': %s", clean, exc)

            return {
                "word": clean,
                "misspelled": True,
                "suggestions": suggestions[:max_suggestions],
                "available": True,
            }
        except Exception as exc:
            logger.warning("[SPELLCHECK] Check failed for '%s': %s", clean, exc)
            return {
                "word": clean,
                "misspelled": False,
                "suggestions": [],
                "available": False,
            }

    def _add_word_impl(self, clean: str) -> Dict[str, Any]:
        checker = self._ensure_checker_on_worker()
        if checker is None:
            return {"success": False, "error": self._unavailable_reason or "Spellcheck unavailable."}
        try:
            checker.Add(clean)
            return {"success": True, "word": clean}
        except Exception as exc:
            logger.warning("[SPELLCHECK] Add failed for '%s': %s", clean, exc)
            return {"success": False, "error": str(exc)}

    def _ignore_word_impl(self, clean: str) -> Dict[str, Any]:
        checker = self._ensure_checker_on_worker()
        if checker is None:
            return {"success": False, "error": self._unavailable_reason or "Spellcheck unavailable."}
        try:
            checker.Ignore(clean)
            return {"success": True, "word": clean}
        except Exception as exc:
            logger.warning("[SPELLCHECK] Ignore failed for '%s': %s", clean, exc)
            return {"success": False, "error": str(exc)}

    def check_and_suggest(self, word: str, max_suggestions: int = 8) -> Dict[str, Any]:
        clean = _sanitize_word(word)
        if not _is_checkable_word(clean):
            return {
                "word": clean,
                "misspelled": False,
                "suggestions": [],
                "available": sys.platform == "win32",
            }
        limit = max(1, min(int(max_suggestions or 8), 20))
        try:
            return self._get_executor().submit(self._check_and_suggest_impl, clean, limit).result(timeout=5.0)
        except Exception as exc:
            logger.warning("[SPELLCHECK] Worker error in check_and_suggest: %s", exc)
            return {
                "word": clean,
                "misspelled": False,
                "suggestions": [],
                "available": False,
            }

    def add_to_dictionary(self, word: str) -> Dict[str, Any]:
        clean = _sanitize_word(word)
        if not _is_checkable_word(clean):
            return {"success": False, "error": "Invalid word."}
        try:
            return self._get_executor().submit(self._add_word_impl, clean).result(timeout=5.0)
        except Exception as exc:
            logger.warning("[SPELLCHECK] Worker error in add_to_dictionary: %s", exc)
            return {"success": False, "error": str(exc)}

    def ignore_word(self, word: str) -> Dict[str, Any]:
        clean = _sanitize_word(word)
        if not _is_checkable_word(clean):
            return {"success": False, "error": "Invalid word."}
        try:
            return self._get_executor().submit(self._ignore_word_impl, clean).result(timeout=5.0)
        except Exception as exc:
            logger.warning("[SPELLCHECK] Worker error in ignore_word: %s", exc)
            return {"success": False, "error": str(exc)}


_SERVICE_LOCK = threading.Lock()
_SERVICE_INSTANCE: Optional[SpellCheckService] = None


def get_spellcheck_service() -> SpellCheckService:
    global _SERVICE_INSTANCE
    with _SERVICE_LOCK:
        if _SERVICE_INSTANCE is None:
            _SERVICE_INSTANCE = SpellCheckService()
        return _SERVICE_INSTANCE


def check_and_suggest(word: str, max_suggestions: int = 8) -> Dict[str, Any]:
    return get_spellcheck_service().check_and_suggest(word, max_suggestions=max_suggestions)


def add_to_dictionary(word: str) -> Dict[str, Any]:
    return get_spellcheck_service().add_to_dictionary(word)


def ignore_word(word: str) -> Dict[str, Any]:
    return get_spellcheck_service().ignore_word(word)
