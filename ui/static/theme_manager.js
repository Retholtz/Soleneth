/* ==========================================================================
   SOLENETH - UNIFIED THEME ENGINE, PRESETS & CUSTOMIZER MODAL
   ========================================================================== */
(function (root) {
  "use strict";

  // ---------------------------------------------------------------------------
  // Token Registry
  // ---------------------------------------------------------------------------
  const TOKEN_DEFS = [
    // Core Surfaces
    { key: "bg_core", group: "core", category: "Surfaces", label: "App Background", cssVars: ["--bg-core"], hint: "Main window backdrop" },
    { key: "bg_panel", group: "core", category: "Surfaces", label: "Panel Background", cssVars: ["--bg-panel"], hint: "Header, sidebars & rails" },
    { key: "bg_card", group: "core", category: "Surfaces", label: "Card Surface", cssVars: ["--bg-card"], hint: "Cards, modals & containers" },
    { key: "bg_input", group: "core", category: "Surfaces", label: "Input Background", cssVars: ["--bg-input"], hint: "Fields, selects & textareas" },
    // Core Text
    { key: "text_main", group: "core", category: "Text", label: "Primary Text", cssVars: ["--text-main"], hint: "Main readable body text" },
    { key: "text_secondary", group: "core", category: "Text", label: "Secondary Text", cssVars: ["--text-secondary"], hint: "Subheadings & descriptions" },
    { key: "text_dim", group: "core", category: "Text", label: "Muted / Dim Text", cssVars: ["--text-dim", "--text-muted"], hint: "Hints, labels & metadata" },
    // Core Accents & Borders
    { key: "win_accent", group: "core", category: "Accents & Borders", label: "Primary Accent", cssVars: ["--win-accent"], hint: "Active controls & highlights" },
    { key: "border_subtle", group: "core", category: "Accents & Borders", label: "Subtle Border", cssVars: ["--border-subtle"], hint: "Dividers & card outlines" },
    { key: "accent_cyan", group: "core", category: "Accents & Borders", label: "Cyan Accent", cssVars: ["--accent-cyan"], hint: "Info links & badges" },
    { key: "accent_emerald", group: "core", category: "Accents & Borders", label: "Emerald Accent", cssVars: ["--accent-emerald"], hint: "Positive & live highlights" },
    { key: "accent_amber", group: "core", category: "Accents & Borders", label: "Amber Accent", cssVars: ["--accent-amber"], hint: "Warnings & gold accents" },
    { key: "accent_rose", group: "core", category: "Accents & Borders", label: "Rose Accent", cssVars: ["--accent-rose"], hint: "Alerts & destructive accents" },
    // Core Status
    { key: "status_green", group: "core", category: "Status", label: "Status Green", cssVars: ["--status-green"], hint: "Success & connected state" },
    { key: "status_yellow", group: "core", category: "Status", label: "Status Warning", cssVars: ["--status-yellow"], hint: "Caution & pending state" },
    { key: "status_red", group: "core", category: "Status", label: "Status Error", cssVars: ["--status-red"], hint: "Error & offline state" },
    // Advanced Optional Overrides (auto-derived when blank)
    { key: "bg_hover", group: "advanced", category: "Advanced", label: "Hover Surface", cssVars: ["--bg-hover"], hint: "Auto-derived from Card" },
    { key: "bg_elevated", group: "advanced", category: "Advanced", label: "Elevated Surface", cssVars: ["--bg-elevated"], hint: "Auto-derived from Panel" },
    { key: "bg_deep", group: "advanced", category: "Advanced", label: "Deep Surface", cssVars: ["--bg-deep"], hint: "Auto-derived from App Background" },
    { key: "text_bright", group: "advanced", category: "Advanced", label: "Bright Text", cssVars: ["--text-bright"], hint: "Auto-derived from Primary Text" },
    { key: "win_accent_hover", group: "advanced", category: "Advanced", label: "Accent Hover", cssVars: ["--win-accent-hover"], hint: "Auto-derived from Primary Accent" },
    { key: "border_focus", group: "advanced", category: "Advanced", label: "Focus Border", cssVars: ["--border-focus"], hint: "Auto-derived from Primary Accent" },
    { key: "status_gray", group: "advanced", category: "Advanced", label: "Status Neutral", cssVars: ["--status-gray"], hint: "Auto-derived from Muted Text" },
  ];

  const CORE_TOKEN_DEFS = TOKEN_DEFS.filter((t) => t.group === "core");
  const ADVANCED_TOKEN_DEFS = TOKEN_DEFS.filter((t) => t.group === "advanced");
  const ALLOWED_COLOR_KEYS = new Set(TOKEN_DEFS.map((t) => t.key));

  const MANAGED_CSS_VARS = [
    "--bg-core",
    "--bg-panel",
    "--bg-card",
    "--bg-input",
    "--bg-hover",
    "--bg-elevated",
    "--bg-deep",
    "--bg-glass",
    "--border-subtle",
    "--border-focus",
    "--win-accent",
    "--win-accent-hover",
    "--win-accent-glow",
    "--status-green",
    "--status-yellow",
    "--status-red",
    "--status-gray",
    "--text-main",
    "--text-dim",
    "--text-bright",
    "--text-secondary",
    "--text-muted",
    "--accent-cyan",
    "--accent-emerald",
    "--accent-amber",
    "--accent-rose",
    "--accent-violet",
  ];

  // ---------------------------------------------------------------------------
  // Built-in Starter Palettes
  // ---------------------------------------------------------------------------
  const BUILTIN_PRESETS = [
    {
      id: "windows_dark",
      name: "Windows Dark",
      base: "dark",
      showInDropdown: false,
      colors: {
        bg_core: "#202020",
        bg_panel: "#262626",
        bg_card: "#2d2d2d",
        bg_input: "#1f1f1f",
        bg_hover: "#383838",
        bg_elevated: "#1e293b",
        bg_deep: "#0f172a",
        border_subtle: "#3d3d3d",
        border_focus: "#0078d4",
        win_accent: "#0078d4",
        win_accent_hover: "#1084d8",
        status_green: "#107c41",
        status_yellow: "#d83b01",
        status_red: "#e81123",
        status_gray: "#767676",
        text_main: "#ffffff",
        text_secondary: "#cbd5e1",
        text_dim: "#a6a6a6",
        text_bright: "#ffffff",
        accent_cyan: "#38bdf8",
        accent_emerald: "#34d399",
        accent_amber: "#fbbf24",
        accent_rose: "#fca5a5",
      },
    },
    {
      id: "windows_light",
      name: "Windows Light",
      base: "light",
      showInDropdown: false,
      colors: {
        bg_core: "#f1f5f9",
        bg_panel: "#f8fafc",
        bg_card: "#ffffff",
        bg_input: "#ffffff",
        bg_hover: "#e2e8f0",
        bg_elevated: "#f1f5f9",
        bg_deep: "#e2e8f0",
        border_subtle: "#cbd5e1",
        border_focus: "#0078d4",
        win_accent: "#0078d4",
        win_accent_hover: "#0066b4",
        status_green: "#107c41",
        status_yellow: "#d83b01",
        status_red: "#e81123",
        status_gray: "#767676",
        text_main: "#0f172a",
        text_secondary: "#1e293b",
        text_dim: "#475569",
        text_bright: "#020617",
        accent_cyan: "#0369a1",
        accent_emerald: "#047857",
        accent_amber: "#b45309",
        accent_rose: "#b91c1c",
      },
    },
    {
      id: "midnight_slate",
      name: "Midnight Slate",
      base: "dark",
      showInDropdown: true,
      colors: {
        bg_core: "#0f172a",
        bg_panel: "#162033",
        bg_card: "#1e293b",
        bg_input: "#0b1220",
        border_subtle: "#334155",
        win_accent: "#38bdf8",
        status_green: "#10b981",
        status_yellow: "#f59e0b",
        status_red: "#ef4444",
        text_main: "#f1f5f9",
        text_secondary: "#cbd5e1",
        text_dim: "#94a3b8",
        accent_cyan: "#38bdf8",
        accent_emerald: "#34d399",
        accent_amber: "#fbbf24",
        accent_rose: "#fb7185",
      },
    },
    {
      id: "cyberpunk_neon",
      name: "Cyberpunk Pink",
      base: "dark",
      showInDropdown: true,
      colors: {
        bg_core: "#0b0c15",
        bg_panel: "#131524",
        bg_card: "#1a1d30",
        bg_input: "#090a12",
        border_subtle: "#2f2a52",
        win_accent: "#e11d8f",
        status_green: "#06d6a0",
        status_yellow: "#facc15",
        status_red: "#ff4d6d",
        text_main: "#f5f3ff",
        text_secondary: "#d8b4fe",
        text_dim: "#9ca3c9",
        accent_cyan: "#00d2ff",
        accent_emerald: "#06d6a0",
        accent_amber: "#facc15",
        accent_rose: "#ff4d6d",
      },
    },
    {
      id: "cyberpunk_blue",
      name: "Cyberpunk Blue",
      base: "dark",
      showInDropdown: true,
      colors: {
        bg_core: "#080b12",
        bg_panel: "#0e1422",
        bg_card: "#141d30",
        bg_input: "#060910",
        border_subtle: "#1f3554",
        win_accent: "#00b4ff",
        status_green: "#06d6a0",
        status_yellow: "#facc15",
        status_red: "#ff4d6d",
        text_main: "#eef6ff",
        text_secondary: "#b8d4f0",
        text_dim: "#7a95b5",
        accent_cyan: "#00e5ff",
        accent_emerald: "#06d6a0",
        accent_amber: "#fbbf24",
        accent_rose: "#ff4d6d",
      },
    },
    {
      id: "warm_parchment",
      name: "Warm Parchment",
      base: "light",
      showInDropdown: true,
      colors: {
        bg_core: "#f4ede2",
        bg_panel: "#faf6ef",
        bg_card: "#fffdf9",
        bg_input: "#ffffff",
        border_subtle: "#d6cab8",
        win_accent: "#b45309",
        status_green: "#15803d",
        status_yellow: "#c2410c",
        status_red: "#b91c1c",
        text_main: "#231914",
        text_secondary: "#43342b",
        text_dim: "#6b5a4e",
        accent_cyan: "#0f766e",
        accent_emerald: "#15803d",
        accent_amber: "#b45309",
        accent_rose: "#be123c",
      },
    },
    {
      id: "rose_blossom",
      name: "Rose Blossom",
      base: "light",
      showInDropdown: true,
      colors: {
        bg_core: "#fdf2f8",
        bg_panel: "#fce7f3",
        bg_card: "#ffffff",
        bg_input: "#ffffff",
        border_subtle: "#f3c6dd",
        win_accent: "#db2777",
        status_green: "#15803d",
        status_yellow: "#c2410c",
        status_red: "#be123c",
        text_main: "#3b1025",
        text_secondary: "#6b2145",
        text_dim: "#8c4a6b",
        accent_cyan: "#0369a1",
        accent_emerald: "#047857",
        accent_amber: "#b45309",
        accent_rose: "#be123c",
      },
    },
    {
      id: "lavender_mist",
      name: "Lavender Mist",
      base: "light",
      showInDropdown: true,
      colors: {
        bg_core: "#f5f3ff",
        bg_panel: "#ede9fe",
        bg_card: "#ffffff",
        bg_input: "#ffffff",
        border_subtle: "#d8ccfb",
        win_accent: "#7c3aed",
        status_green: "#15803d",
        status_yellow: "#c2410c",
        status_red: "#b91c1c",
        text_main: "#1e1238",
        text_secondary: "#3e2a66",
        text_dim: "#65528a",
        accent_cyan: "#0369a1",
        accent_emerald: "#047857",
        accent_amber: "#b45309",
        accent_rose: "#be123c",
      },
    },
    {
      id: "arctic_sky",
      name: "Arctic Sky",
      base: "light",
      showInDropdown: true,
      colors: {
        bg_core: "#eef6fb",
        bg_panel: "#e3f0f8",
        bg_card: "#ffffff",
        bg_input: "#ffffff",
        border_subtle: "#bfd9ea",
        win_accent: "#0284c7",
        status_green: "#15803d",
        status_yellow: "#c2410c",
        status_red: "#be123c",
        text_main: "#0c2438",
        text_secondary: "#244763",
        text_dim: "#4b6b84",
        accent_cyan: "#0369a1",
        accent_emerald: "#047857",
        accent_amber: "#b45309",
        accent_rose: "#be123c",
      },
    },
    {
      id: "royal_amethyst",
      name: "Royal Amethyst",
      base: "dark",
      showInDropdown: true,
      colors: {
        bg_core: "#140e24",
        bg_panel: "#1c1433",
        bg_card: "#251b42",
        bg_input: "#0f0a1c",
        border_subtle: "#3e2f66",
        win_accent: "#a855f7",
        status_green: "#10b981",
        status_yellow: "#f59e0b",
        status_red: "#f43f5e",
        text_main: "#f5f3ff",
        text_secondary: "#ddd6fe",
        text_dim: "#a799cc",
        accent_cyan: "#38bdf8",
        accent_emerald: "#34d399",
        accent_amber: "#fbbf24",
        accent_rose: "#f472b6",
      },
    },
    {
      id: "emerald_forest",
      name: "Emerald Forest",
      base: "dark",
      showInDropdown: true,
      colors: {
        bg_core: "#0d1915",
        bg_panel: "#12221c",
        bg_card: "#182d25",
        bg_input: "#09130f",
        border_subtle: "#28463a",
        win_accent: "#10b981",
        status_green: "#22c55e",
        status_yellow: "#eab308",
        status_red: "#f43f5e",
        text_main: "#ecfdf5",
        text_secondary: "#a7f3d0",
        text_dim: "#7fa896",
        accent_cyan: "#2dd4bf",
        accent_emerald: "#34d399",
        accent_amber: "#fbbf24",
        accent_rose: "#fda4af",
      },
    },
    {
      id: "solarized_dark",
      name: "Solarized Dark",
      base: "dark",
      showInDropdown: true,
      colors: {
        bg_core: "#002b36",
        bg_panel: "#073642",
        bg_card: "#0a404e",
        bg_input: "#00212b",
        border_subtle: "#1e5160",
        win_accent: "#268bd2",
        status_green: "#859900",
        status_yellow: "#b58900",
        status_red: "#dc322f",
        text_main: "#eee8d5",
        text_secondary: "#d3cbb7",
        text_dim: "#93a1a1",
        accent_cyan: "#2aa198",
        accent_emerald: "#859900",
        accent_amber: "#b58900",
        accent_rose: "#d33682",
      },
    },
    {
      id: "high_contrast",
      name: "High Contrast Dark",
      base: "dark",
      showInDropdown: true,
      colors: {
        bg_core: "#000000",
        bg_panel: "#0a0a0a",
        bg_card: "#121212",
        bg_input: "#000000",
        border_subtle: "#64748b",
        win_accent: "#38bdf8",
        status_green: "#22c55e",
        status_yellow: "#facc15",
        status_red: "#ff4d4f",
        text_main: "#ffffff",
        text_secondary: "#e2e8f0",
        text_dim: "#cbd5e1",
        accent_cyan: "#7dd3fc",
        accent_emerald: "#4ade80",
        accent_amber: "#fde047",
        accent_rose: "#fca5a5",
      },
    },
  ];

  // ---------------------------------------------------------------------------
  // Color Math Helpers
  // ---------------------------------------------------------------------------
  function normalizeHex(val) {
    if (typeof val !== "string") return null;
    const s = val.trim();
    if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toLowerCase();
    const shortMatch = s.match(/^#([0-9a-fA-F]{3})$/);
    if (shortMatch) {
      const c = shortMatch[1].toLowerCase();
      return `#${c[0]}${c[0]}${c[1]}${c[1]}${c[2]}${c[2]}`;
    }
    return null;
  }

  function hexToRgb(hex) {
    const clean = normalizeHex(hex);
    if (!clean) return null;
    return {
      r: parseInt(clean.slice(1, 3), 16),
      g: parseInt(clean.slice(3, 5), 16),
      b: parseInt(clean.slice(5, 7), 16),
    };
  }

  function clampByte(n) {
    return Math.max(0, Math.min(255, Math.round(n)));
  }

  function rgbToHex(r, g, b) {
    const toHex = (n) => clampByte(n).toString(16).padStart(2, "0");
    return `#${toHex(r)}${toHex(g)}${toHex(b)}`;
  }

  function rgbToHsl(r, g, b) {
    const rn = r / 255;
    const gn = g / 255;
    const bn = b / 255;
    const max = Math.max(rn, gn, bn);
    const min = Math.min(rn, gn, bn);
    let h = 0;
    let s = 0;
    const l = (max + min) / 2;
    if (max !== min) {
      const d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      if (max === rn) h = (gn - bn) / d + (gn < bn ? 6 : 0);
      else if (max === gn) h = (bn - rn) / d + 2;
      else h = (rn - gn) / d + 4;
      h /= 6;
    }
    return { h, s, l };
  }

  function hslToRgb(h, s, l) {
    if (s === 0) {
      const v = l * 255;
      return { r: v, g: v, b: v };
    }
    const hue2rgb = (p, q, t) => {
      let tn = t;
      if (tn < 0) tn += 1;
      if (tn > 1) tn -= 1;
      if (tn < 1 / 6) return p + (q - p) * 6 * tn;
      if (tn < 1 / 2) return q;
      if (tn < 2 / 3) return p + (q - p) * (2 / 3 - tn) * 6;
      return p;
    };
    const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
    const p = 2 * l - q;
    return {
      r: hue2rgb(p, q, h + 1 / 3) * 255,
      g: hue2rgb(p, q, h) * 255,
      b: hue2rgb(p, q, h - 1 / 3) * 255,
    };
  }

  function shiftLightness(hex, delta) {
    const rgb = hexToRgb(hex);
    if (!rgb) return hex;
    const hsl = rgbToHsl(rgb.r, rgb.g, rgb.b);
    const nextL = Math.max(0, Math.min(1, hsl.l + delta));
    const out = hslToRgb(hsl.h, hsl.s, nextL);
    return rgbToHex(out.r, out.g, out.b);
  }

  function relativeLuminance(hex) {
    const rgb = hexToRgb(hex);
    if (!rgb) return 0;
    const chan = (c) => {
      const s = c / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * chan(rgb.r) + 0.7152 * chan(rgb.g) + 0.0722 * chan(rgb.b);
  }

  function contrastRatio(fg, bg) {
    const l1 = relativeLuminance(fg);
    const l2 = relativeLuminance(bg);
    const lighter = Math.max(l1, l2);
    const darker = Math.min(l1, l2);
    return (lighter + 0.05) / (darker + 0.05);
  }

  function rgbaString(hex, alpha) {
    const rgb = hexToRgb(hex);
    if (!rgb) return `rgba(0, 0, 0, ${alpha})`;
    return `rgba(${rgb.r}, ${rgb.g}, ${rgb.b}, ${alpha})`;
  }

  // ---------------------------------------------------------------------------
  // Theme Resolution & Variable Map Builder
  // ---------------------------------------------------------------------------
  function getBuiltinPreset(id) {
    return BUILTIN_PRESETS.find((p) => p.id === id) || null;
  }

  function sanitizeColorsObj(rawColors) {
    const out = {};
    if (!rawColors || typeof rawColors !== "object") return out;
    Object.keys(rawColors).forEach((k) => {
      if (!ALLOWED_COLOR_KEYS.has(k)) return;
      const hx = normalizeHex(rawColors[k]);
      if (hx) out[k] = hx;
    });
    return out;
  }

  function normalizeBasePref(basePref) {
    const b = String(basePref || "auto").trim().toLowerCase();
    return b === "light" || b === "dark" ? b : "auto";
  }

  function sanitizeThemeObj(rawTheme) {
    if (!rawTheme || typeof rawTheme !== "object") {
      return { base: "auto", colors: {} };
    }
    const base = normalizeBasePref(rawTheme.base);
    const srcColors = rawTheme.colors && typeof rawTheme.colors === "object" ? rawTheme.colors : rawTheme;
    return { base, colors: sanitizeColorsObj(srcColors) };
  }

  function slugifyPresetId(name) {
    const clean = String(name || "")
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "_")
      .replace(/^_+|_+$/g, "");
    return (`user_${clean || "preset"}`).slice(0, 64);
  }

  function resolveBaseMode(colors, basePref) {
    const pref = normalizeBasePref(basePref);
    if (pref === "light" || pref === "dark") return pref;
    const bgCore = normalizeHex(colors?.bg_core) || "#202020";
    return relativeLuminance(bgCore) >= 0.4 ? "light" : "dark";
  }

  function buildCssVariableMap(themeObj) {
    const sanitized = sanitizeThemeObj(themeObj);
    const raw = sanitized.colors;
    const resolvedBase = resolveBaseMode(raw, sanitized.base);
    const fallbackPalette = resolvedBase === "light"
      ? getBuiltinPreset("windows_light").colors
      : getBuiltinPreset("windows_dark").colors;

    // Fill missing core keys from base starter palette
    const colors = {};
    CORE_TOKEN_DEFS.forEach((def) => {
      colors[def.key] = raw[def.key] || fallbackPalette[def.key];
    });

    // Advanced keys: honor explicit override, else auto-derive cleanly
    const isLight = resolvedBase === "light";
    colors.bg_hover = raw.bg_hover || shiftLightness(colors.bg_card, isLight ? -0.07 : 0.06);
    colors.bg_elevated = raw.bg_elevated || shiftLightness(colors.bg_panel, isLight ? -0.03 : 0.04);
    colors.bg_deep = raw.bg_deep || shiftLightness(colors.bg_core, isLight ? -0.06 : -0.05);
    colors.text_bright = raw.text_bright || (isLight ? shiftLightness(colors.text_main, -0.05) : "#ffffff");
    colors.win_accent_hover = raw.win_accent_hover || shiftLightness(colors.win_accent, isLight ? -0.07 : 0.07);
    colors.border_focus = raw.border_focus || colors.win_accent;
    colors.status_gray = raw.status_gray || shiftLightness(colors.text_dim, isLight ? 0.08 : -0.1);

    const vars = {};
    TOKEN_DEFS.forEach((def) => {
      def.cssVars.forEach((cssVar) => {
        vars[cssVar] = colors[def.key];
      });
    });

    vars["--win-accent-glow"] = rgbaString(colors.win_accent, isLight ? 0.22 : 0.32);
    vars["--bg-glass"] = rgbaString(colors.bg_deep, isLight ? 0.92 : 0.78);
    vars["--accent-violet"] = isLight ? "#7c3aed" : "#c084fc";
    if (themeObj && themeObj.id === "warm_parchment") {
      vars["--accent-violet"] = "#6d28d9";
    } else if (themeObj && themeObj.id === "rose_blossom") {
      vars["--accent-violet"] = "#9333ea";
    } else if (themeObj && (themeObj.id === "lavender_mist" || themeObj.id === "arctic_sky")) {
      vars["--accent-violet"] = "#6d28d9";
    } else if (themeObj && (themeObj.id === "cyberpunk_neon" || themeObj.id === "royal_amethyst")) {
      vars["--accent-violet"] = "#c084fc";
    } else if (themeObj && themeObj.id === "cyberpunk_blue") {
      vars["--accent-violet"] = "#a78bfa";
    }

    return { resolvedBase, vars, colors, explicitAdvancedKeys: ADVANCED_TOKEN_DEFS.filter((d) => Boolean(raw[d.key])).map((d) => d.key) };
  }

  function makeSwatches(colors) {
    return [
      colors.bg_core,
      colors.bg_panel,
      colors.bg_card,
      colors.win_accent,
      colors.text_main,
    ];
  }

  function resolveThemeState(themePref, opts) {
    const options = opts || {};
    const rawPref = String(themePref || "system").trim();
    const prefLow = rawPref.toLowerCase();
    const userPresets = Array.isArray(options.userPresets) ? options.userPresets : [];
    const customTheme = options.customTheme && typeof options.customTheme === "object" ? options.customTheme : null;

    let windowsIsDark = true;
    if (typeof options.windowsIsDark === "boolean") {
      windowsIsDark = options.windowsIsDark;
    } else if (root.matchMedia) {
      windowsIsDark = !root.matchMedia("(prefers-color-scheme: light)").matches;
    }

    // Saved or Built-in preset
    if (prefLow.startsWith("preset:")) {
      const targetId = rawPref.slice(7).trim();
      const userMatch = userPresets.find((p) => p && p.id === targetId);
      const builtinMatch = userMatch ? null : getBuiltinPreset(targetId);
      const match = userMatch || builtinMatch;
      if (match) {
        const built = buildCssVariableMap({ id: match.id, base: match.base, colors: match.colors });
        return {
          pref: `preset:${match.id}`,
          kind: "preset",
          presetId: match.id,
          isUserPreset: Boolean(userMatch),
          resolvedBase: built.resolvedBase,
          label: match.name,
          swatchColors: makeSwatches(built.colors),
          vars: built.vars,
          colors: built.colors,
        };
      }
      // Unknown/deleted preset: gracefully fall back to customTheme (if populated) else dark
      if (customTheme && Object.keys(sanitizeColorsObj(customTheme.colors || customTheme)).length > 0) {
        const built = buildCssVariableMap(customTheme);
        return {
          pref: "custom",
          kind: "custom",
          resolvedBase: built.resolvedBase,
          label: "Custom Theme",
          swatchColors: makeSwatches(built.colors),
          vars: built.vars,
          colors: built.colors,
        };
      }
      const fallback = getBuiltinPreset("windows_dark");
      return {
        pref: "dark",
        kind: "standard",
        resolvedBase: "dark",
        label: "Dark Theme",
        swatchColors: makeSwatches(fallback.colors),
        vars: null,
        colors: fallback.colors,
      };
    }

    // Custom theme
    if (prefLow === "custom") {
      const built = buildCssVariableMap(customTheme || {});
      return {
        pref: "custom",
        kind: "custom",
        resolvedBase: built.resolvedBase,
        label: "Custom Theme",
        swatchColors: makeSwatches(built.colors),
        vars: built.vars,
        colors: built.colors,
      };
    }

    // Standard Light / Dark / System
    let resolvedBase = "dark";
    let label = "Dark Theme";
    let normalizedPref = "dark";
    if (prefLow === "light") {
      resolvedBase = "light";
      label = "Light Theme";
      normalizedPref = "light";
    } else if (prefLow === "dark") {
      resolvedBase = "dark";
      label = "Dark Theme";
      normalizedPref = "dark";
    } else {
      resolvedBase = windowsIsDark ? "dark" : "light";
      label = `System (${resolvedBase === "light" ? "Light" : "Dark"})`;
      normalizedPref = "system";
    }
    const basePreset = getBuiltinPreset(resolvedBase === "light" ? "windows_light" : "windows_dark");
    const stdColors = Object.assign({}, basePreset.colors);
    const winAccent = normalizeHex(options.windowsAccentColor);
    if (winAccent) stdColors.win_accent = winAccent;
    return {
      pref: normalizedPref,
      kind: "standard",
      resolvedBase,
      label,
      swatchColors: makeSwatches(stdColors),
      vars: null,
      colors: stdColors,
    };
  }

  function clearManagedCssVars(styleObj) {
    MANAGED_CSS_VARS.forEach((cssVar) => {
      styleObj.removeProperty(cssVar);
    });
  }

  function applyResolvedTheme(resolvedState, windowsAccentColor) {
    if (typeof document === "undefined" || !document.documentElement) return;
    const html = document.documentElement;
    clearManagedCssVars(html.style);
    html.setAttribute("data-theme", resolvedState.resolvedBase);
    html.style.colorScheme = resolvedState.resolvedBase;
    if (resolvedState.vars) {
      Object.keys(resolvedState.vars).forEach((cssVar) => {
        html.style.setProperty(cssVar, resolvedState.vars[cssVar]);
      });
    } else if (resolvedState.kind === "standard") {
      const accent = normalizeHex(windowsAccentColor);
      if (accent) {
        html.style.setProperty("--win-accent", accent);
      }
    }
  }

  // ---------------------------------------------------------------------------
  // Dropdown & Summary Card Rendering
  // ---------------------------------------------------------------------------
  function sortPresetsByName(list) {
    if (!Array.isArray(list)) return [];
    return [...list].sort((a, b) =>
      String(a?.name || "").localeCompare(String(b?.name || ""), undefined, { sensitivity: "base" })
    );
  }

  function populateThemeDropdown(selectEl, userPresets, selectedValue) {
    if (!selectEl) return;
    const presets = sortPresetsByName(userPresets);
    selectEl.innerHTML = "";

    const addOption = (parent, value, text) => {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = text;
      parent.appendChild(opt);
    };

    addOption(selectEl, "system", "System (Follow Windows)");
    addOption(selectEl, "dark", "Dark Theme");
    addOption(selectEl, "light", "Light Theme");

    if (presets.length > 0) {
      const ogUser = document.createElement("optgroup");
      ogUser.label = "Saved Presets";
      presets.forEach((p) => {
        if (!p || !p.id || !p.name) return;
        addOption(ogUser, `preset:${p.id}`, `★ ${p.name}`);
      });
      selectEl.appendChild(ogUser);
    }

    const ogBuiltin = document.createElement("optgroup");
    ogBuiltin.label = "Built-in Palettes";
    sortPresetsByName(BUILTIN_PRESETS.filter((p) => p.showInDropdown)).forEach((p) => {
      addOption(ogBuiltin, `preset:${p.id}`, p.name);
    });
    selectEl.appendChild(ogBuiltin);

    const ogCustom = document.createElement("optgroup");
    ogCustom.label = "Custom";
    addOption(ogCustom, "custom", "Custom Theme");
    selectEl.appendChild(ogCustom);

    const desired = String(selectedValue || "system");
    const hasMatch = Array.from(selectEl.options).some((opt) => opt.value === desired);
    selectEl.value = hasMatch ? desired : "system";
  }

  function renderActiveThemeSummary(resolvedState) {
    if (typeof document === "undefined" || !resolvedState) return;
    const swatchesEl = document.getElementById("themeActiveSwatches");
    if (swatchesEl) {
      swatchesEl.innerHTML = "";
      (resolvedState.swatchColors || []).forEach((hex) => {
        const dot = document.createElement("span");
        dot.className = "theme-swatch-dot";
        dot.style.backgroundColor = hex;
        dot.title = hex;
        swatchesEl.appendChild(dot);
      });
    }
    const badgeEl = document.getElementById("themeActiveSummaryBadge");
    if (badgeEl) {
      const baseText = resolvedState.resolvedBase === "light" ? "Light Base" : "Dark Base";
      badgeEl.textContent = `${resolvedState.label} · ${baseText}`;
    }
  }

  // ---------------------------------------------------------------------------
  // Custom Theme & Presets Modal Controller
  // ---------------------------------------------------------------------------
  const _modalState = {
    wired: false,
    isOpen: false,
    app: null,
    snapshot: null,
    draftBase: "auto",
    draftColors: {}, // explicit color keys (core always set, advanced only when overridden)
    activePresetId: null, // tracks if editor matches a preset unmodified
    dirtySincePreset: false,
  };

  function _ensureUiConfig(app) {
    if (!app.currentConfig) app.currentConfig = {};
    if (!app.currentConfig.ui) app.currentConfig.ui = {};
    if (!Array.isArray(app.currentConfig.ui.custom_theme_presets)) {
      app.currentConfig.ui.custom_theme_presets = [];
    }
    if (!app.currentConfig.ui.custom_theme || typeof app.currentConfig.ui.custom_theme !== "object") {
      app.currentConfig.ui.custom_theme = { base: "auto", colors: {} };
    }
    return app.currentConfig.ui;
  }

  function _setModalStatus(msg, isError) {
    const el = document.getElementById("themeCustomizerStatus");
    if (!el) return;
    el.textContent = msg || "";
    el.classList.toggle("error", Boolean(isError));
  }

  function _updateContrastBadge(colors) {
    const badge = document.getElementById("themeContrastBadge");
    if (!badge) return;
    const ratioCard = contrastRatio(colors.text_main, colors.bg_card);
    const ratioCore = contrastRatio(colors.text_main, colors.bg_core);
    const minRatio = Math.min(ratioCard, ratioCore);
    const formatted = `${minRatio.toFixed(1)}:1`;
    badge.classList.remove("pass", "warn", "fail");
    if (minRatio >= 4.5) {
      badge.classList.add("pass");
      badge.textContent = `Contrast ${formatted} ✓`;
      badge.title = `Text vs Card: ${ratioCard.toFixed(1)}:1 · Text vs Background: ${ratioCore.toFixed(1)}:1 (WCAG AA Pass)`;
    } else if (minRatio >= 3.0) {
      badge.classList.add("warn");
      badge.textContent = `Contrast ${formatted} (Low)`;
      badge.title = `Text vs Card: ${ratioCard.toFixed(1)}:1 · Text vs Background: ${ratioCore.toFixed(1)}:1 (Below 4.5:1 recommended)`;
    } else {
      badge.classList.add("fail");
      badge.textContent = `Contrast ${formatted} ⚠`;
      badge.title = `Text vs Card: ${ratioCard.toFixed(1)}:1 · Text vs Background: ${ratioCore.toFixed(1)}:1 (Hard to read!)`;
    }
  }

  function _syncPickerInputsFromBuilt(built) {
    TOKEN_DEFS.forEach((def) => {
      const colorInp = document.getElementById(`theme-color-${def.key}`);
      const hexInp = document.getElementById(`theme-hex-${def.key}`);
      const resetBtn = document.getElementById(`theme-reset-${def.key}`);
      const val = built.colors[def.key] || "#000000";
      if (colorInp) colorInp.value = val;
      if (hexInp && document.activeElement !== hexInp) hexInp.value = val;
      if (resetBtn) {
        const isOverridden = Boolean(_modalState.draftColors[def.key]);
        resetBtn.disabled = !isOverridden;
        resetBtn.classList.toggle("is-auto", !isOverridden);
        resetBtn.textContent = isOverridden ? "↺ Auto" : "Auto";
      }
    });
    const baseSel = document.getElementById("selectThemeBaseMode");
    if (baseSel) baseSel.value = _modalState.draftBase;
  }

  function buildCrossSurfacePayload(resolvedState) {
    if (!resolvedState) {
      const darkBuilt = buildCssVariableMap({ base: "dark", colors: getBuiltinPreset("windows_dark").colors });
      return {
        theme: "dark",
        pref: "dark",
        label: "Dark Theme",
        is_custom: false,
        tokens: Object.assign({}, darkBuilt.colors, {
          bg_glass: darkBuilt.vars["--bg-glass"],
          win_accent_glow: darkBuilt.vars["--win-accent-glow"],
          accent_violet: darkBuilt.vars["--accent-violet"],
        }),
      };
    }
    const isCustom = resolvedState.kind !== "standard";
    const built = buildCssVariableMap({
      id: resolvedState.presetId,
      base: resolvedState.resolvedBase,
      colors: resolvedState.colors || (
        resolvedState.resolvedBase === "light"
          ? getBuiltinPreset("windows_light").colors
          : getBuiltinPreset("windows_dark").colors
      ),
    });
    const tokens = Object.assign({}, built.colors, {
      bg_glass: resolvedState.vars?.["--bg-glass"] || built.vars["--bg-glass"],
      win_accent_glow: resolvedState.vars?.["--win-accent-glow"] || built.vars["--win-accent-glow"],
      accent_violet: resolvedState.vars?.["--accent-violet"] || built.vars["--accent-violet"],
    });
    return {
      theme: resolvedState.resolvedBase === "light" ? "light" : "dark",
      pref: resolvedState.pref || "system",
      label: resolvedState.label || "Theme",
      is_custom: isCustom,
      tokens,
    };
  }

  function _applyDraftLivePreview() {
    const built = buildCssVariableMap({ base: _modalState.draftBase, colors: _modalState.draftColors });
    const previewState = {
      pref: "custom",
      kind: "custom",
      resolvedBase: built.resolvedBase,
      label: "Custom Preview",
      swatchColors: makeSwatches(built.colors),
      vars: built.vars,
      colors: built.colors,
    };
    const payload = buildCrossSurfacePayload(previewState);
    applyResolvedTheme(previewState, null);
    if (typeof root.syncSandboxedPanelTheme === "function") {
      try { root.syncSandboxedPanelTheme(built.resolvedBase, payload); } catch (_) {}
    }
    if (root.pywebview?.api?.set_overlay_theme) {
      try { root.pywebview.api.set_overlay_theme(built.resolvedBase, payload); } catch (_) {}
    }
    _syncPickerInputsFromBuilt(built);
    _updateContrastBadge(built.colors);
    renderActiveThemeSummary(previewState);
  }

  function _loadPaletteIntoDraft(basePref, colorsObj, activePresetId) {
    const clean = sanitizeColorsObj(colorsObj);
    _modalState.draftBase = normalizeBasePref(basePref);
    _modalState.draftColors = clean;
    _modalState.activePresetId = activePresetId || null;
    _modalState.dirtySincePreset = false;
    _applyDraftLivePreview();
    _renderPresetChips();
  }

  function _renderPresetChip(parent, preset, isUser, isActive, onDelete) {
    const chip = document.createElement("div");
    chip.className = "theme-preset-chip" + (isActive ? " active" : "");

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "theme-preset-chip-btn";
    btn.title = `Load ${preset.name}`;

    const sw = document.createElement("span");
    sw.className = "theme-preset-chip-swatches";
    const built = buildCssVariableMap({ base: preset.base, colors: preset.colors });
    [built.colors.bg_core, built.colors.bg_card, built.colors.win_accent, built.colors.text_main].forEach((hx) => {
      const d = document.createElement("span");
      d.className = "theme-swatch-dot sm";
      d.style.backgroundColor = hx;
      sw.appendChild(d);
    });

    const lbl = document.createElement("span");
    lbl.className = "theme-preset-chip-label";
    lbl.textContent = preset.name;

    btn.appendChild(sw);
    btn.appendChild(lbl);
    btn.addEventListener("click", () => {
      _loadPaletteIntoDraft(preset.base || "auto", preset.colors, preset.id);
      const nameInput = document.getElementById("themePresetNameInput");
      if (nameInput && isUser) nameInput.value = preset.name;
      _setModalStatus(`Loaded "${preset.name}". Tweak colors or click Apply & Save.`);
    });
    chip.appendChild(btn);

    if (isUser && typeof onDelete === "function") {
      const del = document.createElement("button");
      del.type = "button";
      del.className = "theme-preset-delete";
      del.title = `Delete preset "${preset.name}"`;
      del.textContent = "×";
      del.addEventListener("click", (e) => {
        e.stopPropagation();
        onDelete(preset);
      });
      chip.appendChild(del);
    }

    parent.appendChild(chip);
  }

  function _renderPresetChips() {
    const app = _modalState.app;
    if (!app) return;
    const uiCfg = _ensureUiConfig(app);

    const builtinHost = document.getElementById("themeBuiltinPresetList");
    if (builtinHost) {
      builtinHost.innerHTML = "";
      sortPresetsByName(BUILTIN_PRESETS).forEach((p) => {
        const active = !_modalState.dirtySincePreset && _modalState.activePresetId === p.id;
        _renderPresetChip(builtinHost, p, false, active, null);
      });
    }

    const savedHost = document.getElementById("themeSavedPresetList");
    if (savedHost) {
      savedHost.innerHTML = "";
      const userPresets = sortPresetsByName(uiCfg.custom_theme_presets || []);
      if (userPresets.length === 0) {
        const empty = document.createElement("span");
        empty.className = "field-hint";
        empty.textContent = "No saved presets yet. Customize colors below and save a named preset.";
        savedHost.appendChild(empty);
      } else {
        userPresets.forEach((p) => {
          const active = !_modalState.dirtySincePreset && _modalState.activePresetId === p.id;
          _renderPresetChip(savedHost, p, true, active, (target) => {
            _handleDeletePreset(target);
          });
        });
      }
    }
  }

  function _handleDeletePreset(targetPreset) {
    const app = _modalState.app;
    if (!app || !targetPreset) return;
    const uiCfg = _ensureUiConfig(app);
    uiCfg.custom_theme_presets = uiCfg.custom_theme_presets.filter((p) => p && p.id !== targetPreset.id);

    const themeSel = document.getElementById("select-ui-theme");
    const wasActive = uiCfg.theme === `preset:${targetPreset.id}` || (_modalState.snapshot && _modalState.snapshot.pref === `preset:${targetPreset.id}`);
    if (wasActive) {
      // Keep the deleted preset's colors active as Custom so the screen doesn't jump
      uiCfg.custom_theme = { base: normalizeBasePref(targetPreset.base), colors: sanitizeColorsObj(targetPreset.colors) };
      uiCfg.theme = "custom";
      if (_modalState.snapshot) {
        _modalState.snapshot.pref = "custom";
        _modalState.snapshot.customTheme = JSON.parse(JSON.stringify(uiCfg.custom_theme));
      }
    }
    if (_modalState.activePresetId === targetPreset.id) {
      _modalState.activePresetId = null;
    }

    populateThemeDropdown(themeSel, uiCfg.custom_theme_presets, uiCfg.theme || "system");
    _renderPresetChips();
    _setModalStatus(`Deleted preset "${targetPreset.name}".`);
    if (typeof app.scheduleAutoSave === "function") {
      app.scheduleAutoSave("Theme preset deleted");
    }
  }

  function _buildPickerRow(def) {
    const row = document.createElement("div");
    row.className = "theme-picker-row";

    const meta = document.createElement("div");
    meta.className = "theme-picker-meta";
    const lbl = document.createElement("label");
    lbl.className = "theme-picker-label";
    lbl.htmlFor = `theme-color-${def.key}`;
    lbl.textContent = def.label;
    const hint = document.createElement("span");
    hint.className = "theme-picker-hint";
    hint.textContent = def.hint;
    meta.appendChild(lbl);
    meta.appendChild(hint);

    const controls = document.createElement("div");
    controls.className = "theme-picker-controls";

    const colorInp = document.createElement("input");
    colorInp.type = "color";
    colorInp.id = `theme-color-${def.key}`;
    colorInp.className = "theme-color-swatch-input";
    colorInp.value = "#202020";

    const hexInp = document.createElement("input");
    hexInp.type = "text";
    hexInp.id = `theme-hex-${def.key}`;
    hexInp.className = "theme-hex-input";
    hexInp.maxLength = 7;
    hexInp.spellcheck = false;
    hexInp.autocomplete = "off";
    hexInp.setAttribute("aria-label", `${def.label} hex color`);

    const onColorChange = (rawVal, fromHexBox) => {
      const hx = normalizeHex(rawVal);
      if (!hx) return;
      _modalState.draftColors[def.key] = hx;
      _modalState.dirtySincePreset = true;
      if (!fromHexBox) hexInp.value = hx;
      _applyDraftLivePreview();
      _renderPresetChips();
    };

    colorInp.addEventListener("input", () => onColorChange(colorInp.value, false));
    hexInp.addEventListener("input", () => {
      const hx = normalizeHex(hexInp.value);
      if (hx) onColorChange(hx, true);
    });
    hexInp.addEventListener("blur", () => {
      const built = buildCssVariableMap({ base: _modalState.draftBase, colors: _modalState.draftColors });
      hexInp.value = built.colors[def.key] || "#000000";
    });

    controls.appendChild(colorInp);
    controls.appendChild(hexInp);

    if (def.group === "advanced") {
      const resetBtn = document.createElement("button");
      resetBtn.type = "button";
      resetBtn.id = `theme-reset-${def.key}`;
      resetBtn.className = "theme-auto-reset-btn is-auto";
      resetBtn.textContent = "Auto";
      resetBtn.title = "Clear manual override and auto-derive";
      resetBtn.addEventListener("click", () => {
        delete _modalState.draftColors[def.key];
        _modalState.dirtySincePreset = true;
        _applyDraftLivePreview();
        _renderPresetChips();
      });
      controls.appendChild(resetBtn);
    }

    row.appendChild(meta);
    row.appendChild(controls);
    return row;
  }

  function _renderPickerGrids() {
    const coreHost = document.getElementById("themeCorePickersGrid");
    if (coreHost && coreHost.children.length === 0) {
      let lastCategory = null;
      CORE_TOKEN_DEFS.forEach((def) => {
        if (def.category !== lastCategory) {
          lastCategory = def.category;
          const heading = document.createElement("div");
          heading.className = "theme-picker-category";
          heading.textContent = def.category;
          coreHost.appendChild(heading);
        }
        coreHost.appendChild(_buildPickerRow(def));
      });
    }
    const advHost = document.getElementById("themeAdvancedPickersGrid");
    if (advHost && advHost.children.length === 0) {
      ADVANCED_TOKEN_DEFS.forEach((def) => {
        advHost.appendChild(_buildPickerRow(def));
      });
    }
  }

  function _handleSavePreset() {
    const app = _modalState.app;
    if (!app) return;
    const uiCfg = _ensureUiConfig(app);
    const nameInput = document.getElementById("themePresetNameInput");
    const rawName = String(nameInput?.value || "").trim().slice(0, 40).trim();
    if (!rawName) {
      _setModalStatus("Enter a preset name before saving.", true);
      nameInput?.focus();
      return;
    }

    const built = buildCssVariableMap({ base: _modalState.draftBase, colors: _modalState.draftColors });
    const presetColors = sanitizeColorsObj(
      Object.assign(
        {},
        CORE_TOKEN_DEFS.reduce((acc, d) => { acc[d.key] = built.colors[d.key]; return acc; }, {}),
        ADVANCED_TOKEN_DEFS.reduce((acc, d) => { if (_modalState.draftColors[d.key]) acc[d.key] = _modalState.draftColors[d.key]; return acc; }, {})
      )
    );

    const existingIdx = uiCfg.custom_theme_presets.findIndex(
      (p) => p && String(p.name || "").trim().toLowerCase() === rawName.toLowerCase()
    );
    let presetId;
    if (existingIdx >= 0) {
      presetId = uiCfg.custom_theme_presets[existingIdx].id;
      uiCfg.custom_theme_presets[existingIdx] = {
        id: presetId,
        name: rawName,
        base: _modalState.draftBase,
        colors: presetColors,
      };
    } else {
      const baseSlug = slugifyPresetId(rawName);
      presetId = baseSlug;
      let suffix = 2;
      while (
        uiCfg.custom_theme_presets.some((p) => p && p.id === presetId) ||
        BUILTIN_PRESETS.some((p) => p.id === presetId)
      ) {
        const suffixStr = `_${suffix++}`;
        presetId = `${baseSlug.slice(0, 64 - suffixStr.length)}${suffixStr}`;
      }
      if (uiCfg.custom_theme_presets.length >= 50) {
        _setModalStatus("Maximum of 50 saved presets reached. Delete one first.", true);
        return;
      }
      uiCfg.custom_theme_presets.push({
        id: presetId,
        name: rawName,
        base: _modalState.draftBase,
        colors: presetColors,
      });
    }

    uiCfg.theme = `preset:${presetId}`;
    uiCfg.custom_theme = { base: _modalState.draftBase, colors: presetColors };
    _modalState.activePresetId = presetId;
    _modalState.dirtySincePreset = false;
    _modalState.snapshot = {
      pref: uiCfg.theme,
      customTheme: JSON.parse(JSON.stringify(uiCfg.custom_theme)),
    };

    const themeSel = document.getElementById("select-ui-theme");
    populateThemeDropdown(themeSel, uiCfg.custom_theme_presets, uiCfg.theme);
    _renderPresetChips();
    if (typeof app.applyTheme === "function") app.applyTheme(uiCfg.theme);
    if (typeof app.scheduleAutoSave === "function") app.scheduleAutoSave("Theme preset saved");
    _setModalStatus(`Saved preset "${rawName}" and selected it in the dropdown.`);
  }

  function _handleApplyAndSave() {
    const app = _modalState.app;
    if (!app) return;
    const uiCfg = _ensureUiConfig(app);
    const built = buildCssVariableMap({ base: _modalState.draftBase, colors: _modalState.draftColors });

    const savedColors = {};
    CORE_TOKEN_DEFS.forEach((d) => {
      savedColors[d.key] = built.colors[d.key];
    });
    ADVANCED_TOKEN_DEFS.forEach((d) => {
      if (_modalState.draftColors[d.key]) {
        savedColors[d.key] = _modalState.draftColors[d.key];
      }
    });

    uiCfg.custom_theme = { base: _modalState.draftBase, colors: savedColors };

    // Keep preset selected if the user picked one and did not tweak colors
    if (!_modalState.dirtySincePreset && _modalState.activePresetId) {
      uiCfg.theme = `preset:${_modalState.activePresetId}`;
    } else {
      uiCfg.theme = "custom";
    }

    const themeSel = document.getElementById("select-ui-theme");
    populateThemeDropdown(themeSel, uiCfg.custom_theme_presets, uiCfg.theme);
    if (typeof app.applyTheme === "function") app.applyTheme(uiCfg.theme);
    if (typeof app.scheduleAutoSave === "function") app.scheduleAutoSave("Custom theme saved");

    _modalState.snapshot = null;
    closeCustomizer(false);
  }

  function _handleExportJson() {
    const built = buildCssVariableMap({ base: _modalState.draftBase, colors: _modalState.draftColors });
    const nameInput = document.getElementById("themePresetNameInput");
    const exportObj = {
      format: "soleneth-theme-v1",
      name: String(nameInput?.value || "").trim() || "Soleneth Custom Theme",
      base: _modalState.draftBase,
      colors: sanitizeColorsObj(
        Object.assign(
          {},
          CORE_TOKEN_DEFS.reduce((acc, d) => { acc[d.key] = built.colors[d.key]; return acc; }, {}),
          ADVANCED_TOKEN_DEFS.reduce((acc, d) => { if (_modalState.draftColors[d.key]) acc[d.key] = _modalState.draftColors[d.key]; return acc; }, {})
        )
      ),
    };
    const jsonText = JSON.stringify(exportObj, null, 2);
    try {
      const blob = new Blob([jsonText], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "soleneth-theme.json";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      _setModalStatus("Exported soleneth-theme.json.");
    } catch (_) {
      _setModalStatus("Could not download JSON file.", true);
    }
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(jsonText).catch(() => {});
    }
  }

  function _handleImportFile(file) {
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const parsed = JSON.parse(String(reader.result || ""));
        const sanitized = sanitizeThemeObj(parsed);
        if (Object.keys(sanitized.colors).length === 0) {
          _setModalStatus("Invalid theme file: no valid hex colors found.", true);
          return;
        }
        _loadPaletteIntoDraft(sanitized.base, sanitized.colors, null);
        _modalState.dirtySincePreset = true;
        const nameInput = document.getElementById("themePresetNameInput");
        if (nameInput && typeof parsed.name === "string" && parsed.name.trim()) {
          nameInput.value = parsed.name.trim().slice(0, 40);
        }
        _setModalStatus(`Imported ${Object.keys(sanitized.colors).length} color tokens. Click Apply & Save or Save Preset.`);
      } catch (_) {
        _setModalStatus("Could not parse JSON theme file.", true);
      }
    };
    reader.readAsText(file);
  }

  function initModal(app) {
    _modalState.app = app;
    if (_modalState.wired || typeof document === "undefined") return;
    const modal = document.getElementById("modal-theme-customizer");
    if (!modal) return;
    _modalState.wired = true;

    _renderPickerGrids();

    document.getElementById("btnCloseThemeCustomizer")?.addEventListener("click", () => closeCustomizer(true));
    document.getElementById("btnCancelCustomTheme")?.addEventListener("click", () => closeCustomizer(true));
    document.getElementById("btnApplyCustomTheme")?.addEventListener("click", _handleApplyAndSave);
    document.getElementById("btnSaveThemePreset")?.addEventListener("click", _handleSavePreset);
    document.getElementById("themePresetNameInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        _handleSavePreset();
      }
    });

    document.getElementById("selectThemeBaseMode")?.addEventListener("change", (e) => {
      _modalState.draftBase = normalizeBasePref(e.target.value);
      _modalState.dirtySincePreset = true;
      _applyDraftLivePreview();
      _renderPresetChips();
    });

    document.getElementById("btnThemeResetDark")?.addEventListener("click", () => {
      const p = getBuiltinPreset("windows_dark");
      _loadPaletteIntoDraft("dark", p.colors, p.id);
      _setModalStatus("Reset draft to Windows Dark.");
    });
    document.getElementById("btnThemeResetLight")?.addEventListener("click", () => {
      const p = getBuiltinPreset("windows_light");
      _loadPaletteIntoDraft("light", p.colors, p.id);
      _setModalStatus("Reset draft to Windows Light.");
    });

    document.getElementById("btnThemeExportJson")?.addEventListener("click", _handleExportJson);
    const fileInp = document.getElementById("themeImportFileInput");
    document.getElementById("btnThemeImportJson")?.addEventListener("click", () => {
      if (fileInp) {
        fileInp.value = "";
        fileInp.click();
      }
    });
    fileInp?.addEventListener("change", () => {
      const file = fileInp.files && fileInp.files[0];
      if (file) _handleImportFile(file);
    });

    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeCustomizer(true);
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && _modalState.isOpen) {
        closeCustomizer(true);
      }
    });
  }

  function openCustomizer(app, seedOverride) {
    initModal(app);
    const modal = document.getElementById("modal-theme-customizer");
    if (!modal) return;
    const uiCfg = _ensureUiConfig(app);

    _modalState.snapshot = {
      pref: uiCfg.theme || "system",
      customTheme: JSON.parse(JSON.stringify(uiCfg.custom_theme || { base: "auto", colors: {} })),
    };

    const currentResolved = resolveThemeState(uiCfg.theme || "system", {
      customTheme: uiCfg.custom_theme,
      userPresets: uiCfg.custom_theme_presets,
      windowsIsDark: app._windowsIsDark,
      windowsAccentColor: app._windowsAccentColor,
    });

    let initialBase = currentResolved.resolvedBase;
    let initialColors = currentResolved.colors;
    let initialPresetId = currentResolved.kind === "preset" ? currentResolved.presetId : null;

    if (seedOverride && typeof seedOverride === "object") {
      initialBase = normalizeBasePref(seedOverride.base || "auto");
      initialColors = seedOverride.colors || initialColors;
      initialPresetId = null;
    } else if (currentResolved.kind === "custom") {
      initialBase = normalizeBasePref(uiCfg.custom_theme?.base || "auto");
      initialColors = Object.assign({}, currentResolved.colors, sanitizeColorsObj(uiCfg.custom_theme?.colors));
    }

    // Keep only core + explicitly overridden advanced keys in draftColors
    const cleanDraft = {};
    CORE_TOKEN_DEFS.forEach((d) => {
      const hx = normalizeHex(initialColors[d.key]);
      if (hx) cleanDraft[d.key] = hx;
    });
    if (currentResolved.kind === "custom" && uiCfg.custom_theme?.colors) {
      ADVANCED_TOKEN_DEFS.forEach((d) => {
        const hx = normalizeHex(uiCfg.custom_theme.colors[d.key]);
        if (hx) cleanDraft[d.key] = hx;
      });
    } else if (currentResolved.kind === "preset") {
      const presetObj = uiCfg.custom_theme_presets.find((p) => p && p.id === currentResolved.presetId) || getBuiltinPreset(currentResolved.presetId);
      if (presetObj?.colors) {
        ADVANCED_TOKEN_DEFS.forEach((d) => {
          const hx = normalizeHex(presetObj.colors[d.key]);
          if (hx) cleanDraft[d.key] = hx;
        });
      }
    }

    const nameInput = document.getElementById("themePresetNameInput");
    if (nameInput) {
      nameInput.value = currentResolved.isUserPreset ? currentResolved.label : "";
    }

    _setModalStatus("Live preview enabled. Click Cancel to revert unsaved changes.");
    _modalState.isOpen = true;
    modal.classList.remove("hidden");
    _loadPaletteIntoDraft(initialBase, cleanDraft, initialPresetId);
  }

  function closeCustomizer(revert) {
    const modal = document.getElementById("modal-theme-customizer");
    if (modal) modal.classList.add("hidden");
    _modalState.isOpen = false;

    if (revert && _modalState.snapshot && _modalState.app) {
      const app = _modalState.app;
      const uiCfg = _ensureUiConfig(app);
      uiCfg.theme = _modalState.snapshot.pref;
      uiCfg.custom_theme = _modalState.snapshot.customTheme;
      const themeSel = document.getElementById("select-ui-theme");
      if (themeSel) populateThemeDropdown(themeSel, uiCfg.custom_theme_presets, uiCfg.theme);
      if (typeof app.applyTheme === "function") app.applyTheme(uiCfg.theme);
    }
    _modalState.snapshot = null;
  }

  // ---------------------------------------------------------------------------
  // Public API
  // ---------------------------------------------------------------------------
  const api = {
    TOKEN_DEFS,
    CORE_TOKEN_DEFS,
    ADVANCED_TOKEN_DEFS,
    MANAGED_CSS_VARS,
    BUILTIN_PRESETS,
    normalizeHex,
    hexToRgb,
    rgbToHex,
    relativeLuminance,
    contrastRatio,
    shiftLightness,
    resolveBaseMode,
    buildCssVariableMap,
    resolveThemeState,
    applyResolvedTheme,
    buildCrossSurfacePayload,
    populateThemeDropdown,
    renderActiveThemeSummary,
    initModal,
    openCustomizer,
    closeCustomizer,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  root.SolenethTheme = api;
})(typeof window !== "undefined" ? window : globalThis);
