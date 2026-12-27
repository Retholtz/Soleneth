import enum
import unittest
from types import SimpleNamespace

from core.engine import _is_proactive_callout_truncated


class _FakeFinishReason(enum.Enum):
    STOP = "STOP"
    MAX_TOKENS = "MAX_TOKENS"


class TestProactiveCalloutTruncation(unittest.TestCase):
    def test_max_tokens_without_terminal_punctuation_is_truncated(self):
        resp_enum = SimpleNamespace(
            candidates=[SimpleNamespace(finish_reason=_FakeFinishReason.MAX_TOKENS)]
        )
        resp_str = SimpleNamespace(
            candidates=[SimpleNamespace(finish_reason="FinishReason.MAX_TOKENS")]
        )
        self.assertTrue(_is_proactive_callout_truncated(resp_enum, "[CHAR:fenrir] Hyperspace vector locked for A"))
        self.assertTrue(_is_proactive_callout_truncated(resp_str, "Hyperspace vector locked for A"))

    def test_max_tokens_with_terminal_punctuation_is_not_truncated(self):
        resp = SimpleNamespace(
            candidates=[SimpleNamespace(finish_reason=_FakeFinishReason.MAX_TOKENS)]
        )
        for complete in (
            "Hyperspace vector locked for Ao Kond.",
            "Shields holding!",
            "Ready to jump?",
            "Hold on…",
            'Heading out, "Commander"',
            "Standing by.'",
            "Heading out, “Commander”",
            "All clear’",
        ):
            self.assertFalse(_is_proactive_callout_truncated(resp, complete), f"Unexpected truncation for {complete!r}")

    def test_stop_reason_and_missing_candidates_are_not_truncated(self):
        resp_stop = SimpleNamespace(
            candidates=[SimpleNamespace(finish_reason=_FakeFinishReason.STOP)]
        )
        self.assertFalse(_is_proactive_callout_truncated(resp_stop, "Hyperspace vector locked for A"))
        self.assertFalse(_is_proactive_callout_truncated(SimpleNamespace(candidates=[]), "Hyperspace vector locked for A"))
        self.assertFalse(_is_proactive_callout_truncated(SimpleNamespace(), "Hyperspace vector locked for A"))
        self.assertFalse(_is_proactive_callout_truncated(resp_stop, ""))


if __name__ == "__main__":
    unittest.main()
