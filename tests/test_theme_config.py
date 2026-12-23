import unittest

from core.sync_service import extract_portable_config, merge_portable_config
from core.theme_config import (
    BUILTIN_THEME_PRESETS,
    MAX_CUSTOM_PRESETS,
    normalize_hex_color,
    resolve_active_theme_payload,
    sanitize_custom_theme,
    sanitize_custom_theme_presets,
    sanitize_theme_payload,
    sanitize_ui_theme_id,
)


class TestThemeConfig(unittest.TestCase):
    def test_normalize_hex_color(self):
        self.assertEqual(normalize_hex_color("#abc"), "#aabbcc")
        self.assertEqual(normalize_hex_color("  #AABBCC "), "#aabbcc")
        self.assertEqual(normalize_hex_color("#0f172a"), "#0f172a")
        self.assertIsNone(normalize_hex_color("red"))
        self.assertIsNone(normalize_hex_color("#12345"))
        self.assertIsNone(normalize_hex_color("#gggggg"))
        self.assertIsNone(normalize_hex_color(None))
        self.assertIsNone(normalize_hex_color(123))

    def test_sanitize_ui_theme_id(self):
        self.assertEqual(sanitize_ui_theme_id("system"), "system")
        self.assertEqual(sanitize_ui_theme_id("DARK"), "dark")
        self.assertEqual(sanitize_ui_theme_id("Light"), "light")
        self.assertEqual(sanitize_ui_theme_id("custom"), "custom")
        self.assertEqual(sanitize_ui_theme_id("preset:midnight_slate"), "preset:midnight_slate")
        self.assertEqual(sanitize_ui_theme_id("preset:user_my-theme_1"), "preset:user_my-theme_1")
        # Invalid values fall back to 'system'
        self.assertEqual(sanitize_ui_theme_id("preset:"), "system")
        self.assertEqual(sanitize_ui_theme_id("preset:bad space!"), "system")
        self.assertEqual(sanitize_ui_theme_id("preset:" + "a" * 65), "system")
        self.assertEqual(sanitize_ui_theme_id("unknown"), "system")
        self.assertEqual(sanitize_ui_theme_id(None), "system")

    def test_sanitize_custom_theme_nested_and_flat(self):
        nested = sanitize_custom_theme({
            "base": "LIGHT",
            "colors": {
                "bg_core": "#FFF",
                "win_accent": "#0078D4",
                "invalid_key": "#111111",
                "text_main": "not-a-color",
            },
        })
        self.assertEqual(nested, {
            "base": "light",
            "colors": {
                "bg_core": "#ffffff",
                "win_accent": "#0078d4",
            },
        })

        flat = sanitize_custom_theme({
            "bg_core": "#123",
            "text_main": "#EEEEEE",
            "bogus": "#000000",
        })
        self.assertEqual(flat, {
            "base": "auto",
            "colors": {
                "bg_core": "#112233",
                "text_main": "#eeeeee",
            },
        })

        self.assertEqual(sanitize_custom_theme("bad"), {"base": "auto", "colors": {}})

    def test_sanitize_custom_theme_presets(self):
        presets = sanitize_custom_theme_presets([
            {
                "name": "  My Cozy Amber  ",
                "base": "dark",
                "colors": {"bg_core": "#1a1410", "win_accent": "#f59e0b"},
            },
            {
                "id": "user_my_cozy_amber",
                "name": "Duplicate ID Check",
                "base": "light",
                "colors": {"bg_core": "#faf6ef"},
            },
            {
                "name": "   ",
                "colors": {"bg_core": "#000000"},
            },
            {
                "name": "No Valid Colors",
                "colors": {"bg_core": "invalid"},
            },
            "not-a-dict",
        ])
        self.assertEqual(len(presets), 2)
        self.assertEqual(presets[0]["id"], "user_my_cozy_amber")
        self.assertEqual(presets[0]["name"], "My Cozy Amber")
        self.assertEqual(presets[0]["base"], "dark")
        self.assertEqual(presets[1]["id"], "user_my_cozy_amber_2")
        self.assertEqual(presets[1]["name"], "Duplicate ID Check")

        # Enforces max preset count
        many = [
            {"id": f"p_{i}", "name": f"Preset {i}", "colors": {"bg_core": "#111111"}}
            for i in range(MAX_CUSTOM_PRESETS + 10)
        ]
        self.assertEqual(len(sanitize_custom_theme_presets(many)), MAX_CUSTOM_PRESETS)

    def test_portable_sync_preserves_custom_theme_and_presets(self):
        full_cfg = {
            "ui": {
                "theme": "preset:user_amber",
                "custom_theme": {
                    "base": "dark",
                    "colors": {"bg_core": "#1a1410", "win_accent": "#f59e0b"},
                },
                "custom_theme_presets": [
                    {
                        "id": "user_amber",
                        "name": "Amber",
                        "base": "dark",
                        "colors": {"bg_core": "#1a1410", "win_accent": "#f59e0b"},
                    }
                ],
                "dot_monitor": "DISPLAY2",  # machine-local, should not be synced
            }
        }
        portable = extract_portable_config(full_cfg)
        self.assertEqual(portable["ui"]["theme"], "preset:user_amber")
        self.assertEqual(portable["ui"]["custom_theme"], full_cfg["ui"]["custom_theme"])
        self.assertEqual(portable["ui"]["custom_theme_presets"], full_cfg["ui"]["custom_theme_presets"])
        self.assertNotIn("dot_monitor", portable["ui"])

        merged = merge_portable_config({"ui": {"dot_monitor": "LOCAL1"}}, portable)
        self.assertEqual(merged["ui"]["dot_monitor"], "LOCAL1")
        self.assertEqual(merged["ui"]["theme"], "preset:user_amber")
        self.assertEqual(merged["ui"]["custom_theme"], full_cfg["ui"]["custom_theme"])
        self.assertEqual(merged["ui"]["custom_theme_presets"], full_cfg["ui"]["custom_theme_presets"])

    def test_resolve_active_theme_payload(self):
        # Standard themes emit is_custom=False AND populated canonical tokens (Option A)
        p_sys_dark = resolve_active_theme_payload({"theme": "system"}, windows_is_dark=True)
        self.assertEqual(p_sys_dark["theme"], "dark")
        self.assertFalse(p_sys_dark["is_custom"])
        self.assertEqual(p_sys_dark["tokens"]["bg_core"], "#202020")
        self.assertEqual(p_sys_dark["tokens"]["win_accent"], "#0078d4")

        p_sys_light = resolve_active_theme_payload({"theme": "system"}, windows_is_dark=False)
        self.assertEqual(p_sys_light["theme"], "light")
        self.assertFalse(p_sys_light["is_custom"])
        self.assertEqual(p_sys_light["tokens"]["bg_core"], "#f1f5f9")

        p_light = resolve_active_theme_payload({"theme": "light"}, windows_is_dark=True)
        self.assertEqual(p_light["theme"], "light")
        self.assertFalse(p_light["is_custom"])
        self.assertEqual(p_light["tokens"]["bg_card"], "#ffffff")

        # Built-in preset (Warm Parchment -> light base + tokens)
        p_parch = resolve_active_theme_payload({"theme": "preset:warm_parchment"})
        self.assertEqual(p_parch["theme"], "light")
        self.assertTrue(p_parch["is_custom"])
        self.assertEqual(p_parch["label"], "Warm Parchment")
        self.assertEqual(p_parch["tokens"]["bg_core"], "#f4ede2")
        self.assertEqual(p_parch["tokens"]["win_accent"], "#b45309")
        self.assertEqual(p_parch["tokens"]["accent_violet"], "#6d28d9")
        self.assertTrue(p_parch["tokens"]["bg_glass"].startswith("rgba("))
        self.assertTrue(p_parch["tokens"]["win_accent_glow"].startswith("rgba("))

        # User-saved preset
        p_user = resolve_active_theme_payload({
            "theme": "preset:user_cozy",
            "custom_theme_presets": [
                {
                    "id": "user_cozy",
                    "name": "Cozy",
                    "base": "dark",
                    "colors": {"bg_core": "#181412", "win_accent": "#e07a5f"},
                }
            ],
        })
        self.assertEqual(p_user["theme"], "dark")
        self.assertTrue(p_user["is_custom"])
        self.assertEqual(p_user["label"], "Cozy")
        self.assertEqual(p_user["tokens"]["win_accent"], "#e07a5f")

        # Custom theme
        p_custom = resolve_active_theme_payload({
            "theme": "custom",
            "custom_theme": {"base": "auto", "colors": {"bg_core": "#fafafa", "win_accent": "#2563eb"}},
        })
        self.assertEqual(p_custom["theme"], "light")
        self.assertTrue(p_custom["is_custom"])
        self.assertEqual(p_custom["tokens"]["win_accent"], "#2563eb")

    def test_sanitize_theme_payload(self):
        self.assertIsNone(sanitize_theme_payload("bad"))
        clean = sanitize_theme_payload({
            "theme": "LIGHT",
            "pref": "preset:warm_parchment",
            "label": "Warm Parchment",
            "is_custom": True,
            "tokens": {
                "bg_core": "#F4EDE2",
                "bg_glass": "rgba(244, 237, 226, 0.92)",
                "invalid_key": "#111111",
                "win_accent": "javascript:alert(1)",
            },
        })
        self.assertEqual(clean["theme"], "light")
        self.assertTrue(clean["is_custom"])
        self.assertEqual(clean["tokens"], {
            "bg_core": "#f4ede2",
            "bg_glass": "rgba(244, 237, 226, 0.92)",
        })

        # Preserves tokens even when is_custom=False (standard theme tokens for game panels)
        std_clean = sanitize_theme_payload({
            "theme": "dark",
            "pref": "dark",
            "label": "Dark Theme",
            "is_custom": False,
            "tokens": {"bg_core": "#202020", "win_accent": "#0078d4"},
        })
        self.assertFalse(std_clean["is_custom"])
        self.assertEqual(std_clean["tokens"], {"bg_core": "#202020", "win_accent": "#0078d4"})

    def test_new_pink_purple_and_light_presets(self):
        expected = {
            "rose_blossom": ("light", "#db2777", "#9333ea"),
            "lavender_mist": ("light", "#7c3aed", "#6d28d9"),
            "royal_amethyst": ("dark", "#a855f7", "#c084fc"),
            "arctic_sky": ("light", "#0284c7", "#6d28d9"),
        }
        for preset_id, (base, accent, violet) in expected.items():
            self.assertIn(preset_id, BUILTIN_THEME_PRESETS)
            payload = resolve_active_theme_payload({"theme": f"preset:{preset_id}"})
            self.assertTrue(payload["is_custom"])
            self.assertEqual(payload["theme"], base)
            self.assertEqual(payload["tokens"]["win_accent"], accent)
            self.assertEqual(payload["tokens"]["accent_violet"], violet)

        cp_pink = resolve_active_theme_payload({"theme": "preset:cyberpunk_neon"})
        self.assertEqual(cp_pink["label"], "Cyberpunk Pink")
        self.assertTrue(cp_pink["is_custom"])

        cp_blue = resolve_active_theme_payload({"theme": "preset:cyberpunk_blue"})
        self.assertEqual(cp_blue["label"], "Cyberpunk Blue")
        self.assertEqual(cp_blue["theme"], "dark")
        self.assertEqual(cp_blue["tokens"]["win_accent"], "#00b4ff")
        self.assertEqual(cp_blue["tokens"]["accent_violet"], "#a78bfa")


if __name__ == "__main__":
    unittest.main()
