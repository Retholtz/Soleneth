"""
core/document_compiler.py - Deterministic Zero-Invention Compiler for `lecture_spec.json`.

Compiles a Neon-authored `lecture_spec.json` directly into:
  1. High-DPI (`dpi=300`, `bbox_inches="tight"`, >= 10pt font) `matplotlib` chart PNGs
     with pre-save curve continuity verification (`check_curve_continuity`).
  2. A 16:9 widescreen `.pptx` presentation with:
     - Programmatic Slide 1 module roadmap derived strictly from `spec["modules"]`
     - Slide-bound tables and charts rendered strictly on their owning `slide["slide_number"]`
     - Verbatim Neon bullets (zero naive string chopping, zero `...` truncation)
     - Structured `cards[]` layouts (up to 3 cards/slide, auto-splitting onto `(Cont.)` slides if > 3)
     - Full `speaker_notes` injected into PowerPoint's Notes pane
  3. A print-ready `.docx` pocket handout derived exclusively from `spec["handout_sections"]`
     and `spec["canonical_facts"]`.
  4. Automatic post-compile validation via `core.doc_validator.validate_compiled_artifacts`.

All outputs are written to writable per-user paths under `get_outputs_dir(job_id)`
(`%LOCALAPPDATA%\\Soleneth\\outputs\\<job_id>\\` when frozen) and optionally mirrored
to `data/pptx/` and `data/docx/`.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import shutil
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from core.doc_validator import (
    check_curve_continuity,
    validate_compiled_artifacts,
    validate_lecture_spec,
)
from core.logger import get_logger
from core.paths import get_outputs_dir, user_data_path

logger = get_logger("DocumentCompiler")

# Clean clinical / executive color palette
PALETTE_RGB = {
    "navy": (11, 37, 69),
    "blue": (19, 64, 116),
    "teal": (0, 128, 128),
    "light_teal": (224, 242, 241),
    "red": (193, 18, 31),
    "slate_dark": (30, 41, 59),
    "slate_muted": (100, 116, 139),
    "bg_light": (244, 247, 250),
    "white": (255, 255, 255),
    "border": (203, 213, 225),
    "row_alt": (238, 244, 249),
}

CHART_COLORS = ["#134074", "#008080", "#C1121F", "#D97706", "#6D28D9", "#334155"]


def _slugify(name: str, max_len: int = 48) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(name or "document").strip()).strip("_")
    return (cleaned[:max_len].strip("_") or "document")


def render_chart_from_spec(
    chart_spec: Dict[str, Any],
    out_png_path: str,
    *,
    slide_number: int = 0,
) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    """
    Renders a single `chart_spec` dictionary into a 300-DPI PNG with `bbox_inches='tight'`
    and >= 10pt fonts. Runs `check_curve_continuity` BEFORE saving if `smooth_continuous=True`.
    Returns `(png_path_or_None, issues)`.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    issues: List[Dict[str, Any]] = []
    series_list = chart_spec.get("series") or []
    smooth = bool(chart_spec.get("smooth_continuous", False))
    chart_type = str(chart_spec.get("chart_type") or "line").strip().lower()
    loc = f"slide_{slide_number}.chart_spec" if slide_number else "chart_spec"

    for idx, ser in enumerate(series_list):
        if smooth:
            issues.extend(
                check_curve_continuity(
                    ser.get("y") or [],
                    series_name=str(ser.get("name") or f"series_{idx}"),
                    location=f"{loc}.series[{idx}]",
                )
            )
    if any(i.get("severity") == "ERROR" for i in issues):
        return None, issues

    plt.rcParams["font.sans-serif"] = "DejaVu Sans"
    plt.rcParams["font.size"] = 10.5
    plt.rcParams["axes.edgecolor"] = "#CBD5E1"
    plt.rcParams["axes.linewidth"] = 0.9

    fig, ax = plt.subplots(figsize=(6.2, 4.1), dpi=300)

    if chart_type in ("bar", "grouped_bar") and series_list:
        n_series = len(series_list)
        first_x = series_list[0].get("x") or list(range(len(series_list[0].get("y") or [])))
        x_idx = np.arange(len(first_x))
        width = min(0.65 / max(1, n_series), 0.38)
        for s_i, ser in enumerate(series_list):
            y_vals = [float(v) for v in (ser.get("y") or [])]
            offset = (s_i - (n_series - 1) / 2.0) * width
            color = ser.get("color") or CHART_COLORS[s_i % len(CHART_COLORS)]
            bars = ax.bar(
                x_idx + offset,
                y_vals,
                width=width * 0.92,
                label=str(ser.get("name") or f"Series {s_i + 1}"),
                color=color,
                zorder=3,
            )
            labels = ser.get("value_labels") or []
            for b_i, bar in enumerate(bars):
                h = bar.get_height()
                lbl = str(labels[b_i]) if b_i < len(labels) else f"{h:g}"
                ax.text(
                    bar.get_x() + bar.get_width() / 2.0,
                    h + (max(y_vals) * 0.02 if y_vals else 0.5),
                    lbl,
                    ha="center",
                    va="bottom",
                    fontsize=10,
                    fontweight="bold",
                    color="#0B2545",
                )
        ax.set_xticks(x_idx)
        ax.set_xticklabels([str(lbl) for lbl in first_x], fontsize=10, fontweight="bold", color="#0B2545")
        if n_series > 1:
            ax.legend(frameon=True, fontsize=10, loc="best")
        ax.grid(axis="y", linestyle="--", alpha=0.45, zorder=0)
    else:
        # Line / continuous pharmacokinetic / trajectory chart
        for s_i, ser in enumerate(series_list):
            y_vals = np.asarray(ser.get("y") or [], dtype=float)
            raw_x = ser.get("x")
            if raw_x is not None and len(raw_x) == len(y_vals):
                # Support either numeric x or categorical x labels
                if all(isinstance(v, (int, float)) for v in raw_x):
                    x_vals = np.asarray(raw_x, dtype=float)
                    x_labels = None
                else:
                    x_vals = np.arange(len(raw_x))
                    x_labels = [str(v) for v in raw_x]
            else:
                x_vals = np.arange(len(y_vals), dtype=float)
                x_labels = None

            color = ser.get("color") or CHART_COLORS[s_i % len(CHART_COLORS)]
            ls = ser.get("linestyle") or "-"
            marker = ser.get("marker") or ("o" if len(y_vals) <= 12 else None)
            ax.plot(
                x_vals,
                y_vals,
                linewidth=2.5,
                linestyle=ls,
                marker=marker,
                markersize=6 if marker else 0,
                color=color,
                label=str(ser.get("name") or f"Series {s_i + 1}"),
                zorder=3,
            )
            if x_labels is not None:
                ax.set_xticks(x_vals)
                ax.set_xticklabels(x_labels, fontsize=10, fontweight="bold", color="#0B2545")

        if len(series_list) > 1 or any(ser.get("name") for ser in series_list):
            ax.legend(frameon=True, fontsize=10, loc="best")
        ax.grid(True, linestyle="--", alpha=0.4, zorder=0)

    # Optional horizontal target bands or reference lines
    for ann in (chart_spec.get("annotations") or []):
        if isinstance(ann, dict):
            atype = str(ann.get("type") or "").lower()
            if atype == "hspan" and "ymin" in ann and "ymax" in ann:
                ax.axhspan(
                    float(ann["ymin"]),
                    float(ann["ymax"]),
                    color=ann.get("color", "#E0F2F1"),
                    alpha=float(ann.get("alpha", 0.55)),
                    label=ann.get("label"),
                    zorder=1,
                )
            elif atype == "hline" and "y" in ann:
                ax.axhline(
                    float(ann["y"]),
                    color=ann.get("color", "#D97706"),
                    linestyle="--",
                    linewidth=1.4,
                    label=ann.get("label"),
                    zorder=2,
                )
        elif isinstance(ann, str) and ann.strip():
            ax.text(
                0.02,
                0.96,
                ann.strip(),
                transform=ax.transAxes,
                fontsize=10,
                va="top",
                ha="left",
                color="#334155",
                bbox={"boxstyle": "round,pad=0.3", "facecolor": "#F8FAFC", "edgecolor": "#CBD5E1"},
            )

    if chart_spec.get("title"):
        ax.set_title(str(chart_spec["title"]), fontsize=12, fontweight="bold", color="#0B2545", pad=12)
    if chart_spec.get("x_label"):
        ax.set_xlabel(str(chart_spec["x_label"]), fontsize=10.5, fontweight="bold", color="#0B2545")
    if chart_spec.get("y_label"):
        ax.set_ylabel(str(chart_spec["y_label"]), fontsize=10.5, fontweight="bold", color="#0B2545")

    ax.tick_params(axis="both", labelsize=10)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    if ax.get_legend_handles_labels()[1]:
        ax.legend(frameon=True, fontsize=10, loc="best")

    os.makedirs(os.path.dirname(os.path.abspath(out_png_path)), exist_ok=True)
    fig.tight_layout()
    fig.savefig(out_png_path, dpi=300, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return out_png_path, issues


def _fit_picture_box(image_path: str, box_left: float, box_top: float, box_w: float, box_h: float) -> Tuple[float, float, float, float]:
    """Computes centered (left, top, width, height) in inches preserving image aspect ratio."""
    try:
        from PIL import Image
        with Image.open(image_path) as im:
            iw, ih = im.size
        if iw > 0 and ih > 0:
            img_ratio = iw / float(ih)
            box_ratio = box_w / float(box_h)
            if img_ratio >= box_ratio:
                draw_w = box_w
                draw_h = box_w / img_ratio
            else:
                draw_h = box_h
                draw_w = box_h * img_ratio
            left = box_left + (box_w - draw_w) / 2.0
            top = box_top + (box_h - draw_h) / 2.0
            return left, top, draw_w, draw_h
    except Exception:
        pass
    return box_left, box_top, box_w, box_h


def _resolve_local_image_path(raw_path: str, base_dir: Optional[str] = None) -> Optional[str]:
    """Resolves a relative or absolute local image path safely against known roots."""
    cleaned = str(raw_path or "").strip().strip("\"'")
    if not cleaned or cleaned.lower().startswith(("http://", "https://", "data:", "javascript:")):
        return None
    allowed_exts = (".png", ".jpg", ".jpeg", ".webp", ".gif")
    if not cleaned.lower().endswith(allowed_exts):
        return None

    candidates: List[str] = []
    if os.path.isabs(cleaned):
        candidates.append(cleaned)
    else:
        rel_parts = [p for p in re.split(r"[\\/]+", cleaned) if p and p != "."]
        if base_dir:
            candidates.append(os.path.join(base_dir, *rel_parts))
        candidates.append(user_data_path("data", "dossiers", *rel_parts))
        candidates.append(user_data_path(*rel_parts))
        candidates.append(os.path.abspath(cleaned))

    for cand in candidates:
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand)
    return None


def compile_pptx_from_spec(
    spec: Dict[str, Any],
    out_pptx_path: str,
    charts_dir: str,
    slide_images_map: Optional[Dict[int, str]] = None,
) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """
    Deterministically compiles `lecture_spec` into a 16:9 widescreen `.pptx` presentation.
    Returns `(out_pptx_path, rendered_chart_pngs, chart_issues)`.
    """
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    def _rgb(key: str) -> RGBColor:
        r, g, b = PALETTE_RGB[key]
        return RGBColor(r, g, b)

    NAVY = _rgb("navy")
    BLUE = _rgb("blue")
    TEAL = _rgb("teal")
    LIGHT_TEAL = _rgb("light_teal")
    SLATE_DARK = _rgb("slate_dark")
    SLATE_MUTED = _rgb("slate_muted")
    BG_LIGHT = _rgb("bg_light")
    WHITE = _rgb("white")
    BORDER = _rgb("border")
    ROW_ALT = _rgb("row_alt")

    meta = spec.get("metadata") or {}
    deck_title = str(meta.get("title") or "Presentation").strip()
    deck_subtitle = str(meta.get("subtitle") or "").strip()
    audience = str(meta.get("audience") or "").strip()
    modules = spec.get("modules") or []
    slides_spec = spec.get("slides") or []
    total_slides = len(slides_spec)

    mod_map: Dict[Any, Dict[str, Any]] = {m.get("id"): m for m in modules if isinstance(m, dict)}
    os.makedirs(charts_dir, exist_ok=True)

    # Render charts strictly bound to their owning slide_number
    slide_charts: Dict[int, str] = {}
    rendered_pngs: List[str] = []
    chart_issues: List[Dict[str, Any]] = []
    for sl in slides_spec:
        sn = int(sl.get("slide_number") or 0)
        cspec = sl.get("chart_spec")
        if cspec and sn > 0:
            png_path = os.path.join(charts_dir, f"chart_slide_{sn:02d}.png")
            out_png, c_iss = render_chart_from_spec(cspec, png_path, slide_number=sn)
            chart_issues.extend(c_iss)
            if out_png:
                slide_charts[sn] = out_png
                rendered_pngs.append(out_png)

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    def _add_rect(slide, left, top, width, height, fill, border=None, border_pt=0):
        shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(width), Inches(height))
        shp.fill.solid()
        shp.fill.fore_color.rgb = fill
        if border and border_pt > 0:
            shp.line.color.rgb = border
            shp.line.width = Pt(border_pt)
        else:
            shp.line.fill.background()
        return shp

    def _add_header_footer(slide, slide_num: int, mod_label: str, title_text: str):
        _add_rect(slide, 0, 0, 13.333, 7.5, BG_LIGHT)
        _add_rect(slide, 0, 0, 13.333, 1.15, NAVY)
        _add_rect(slide, 0, 1.15, 13.333, 0.06, TEAL)

        if mod_label:
            pill = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.5), Inches(0.14), Inches(5.6), Inches(0.28))
            pill.fill.solid()
            pill.fill.fore_color.rgb = TEAL
            pill.line.fill.background()
            tf_p = pill.text_frame
            tf_p.word_wrap = False
            tf_p.margin_left = Inches(0.1)
            tf_p.margin_top = Inches(0.02)
            p = tf_p.paragraphs[0]
            p.text = mod_label.upper()
            p.font.name = "Calibri"
            p.font.size = Pt(10)
            p.font.bold = True
            p.font.color.rgb = WHITE

        tb = slide.shapes.add_textbox(Inches(0.5), Inches(0.45), Inches(12.3), Inches(0.62))
        tf = tb.text_frame
        tf.word_wrap = True
        tf.margin_left = 0
        tf.margin_top = 0
        pt = tf.paragraphs[0]
        pt.text = f"Slide {slide_num}: {title_text}"
        pt.font.name = "Calibri"
        pt.font.size = Pt(20)
        pt.font.bold = True
        pt.font.color.rgb = WHITE

        _add_rect(slide, 0, 7.12, 13.333, 0.38, WHITE, BORDER, 0.5)
        f_left = slide.shapes.add_textbox(Inches(0.5), Inches(7.16), Inches(9.5), Inches(0.28))
        pf_l = f_left.text_frame.paragraphs[0]
        pf_l.text = f"{deck_title}  |  {audience}" if audience else deck_title
        pf_l.font.name = "Calibri"
        pf_l.font.size = Pt(10)
        pf_l.font.color.rgb = SLATE_MUTED

        f_right = slide.shapes.add_textbox(Inches(11.3), Inches(7.16), Inches(1.5), Inches(0.28))
        pf_r = f_right.text_frame.paragraphs[0]
        pf_r.alignment = PP_ALIGN.RIGHT
        pf_r.text = f"{slide_num} / {total_slides}"
        pf_r.font.name = "Calibri"
        pf_r.font.size = Pt(10)
        pf_r.font.bold = True
        pf_r.font.color.rgb = NAVY

    def _add_bullet_card(slide, left, top, width, height, bullets: List[str], card_title: Optional[str] = None):
        _add_rect(slide, left, top, width, height, WHITE, BORDER, 1.0)
        _add_rect(slide, left, top, 0.08, height, BLUE)
        y_cur = top + 0.14
        if card_title:
            tb_h = slide.shapes.add_textbox(Inches(left + 0.22), Inches(y_cur), Inches(width - 0.35), Inches(0.35))
            ph = tb_h.text_frame.paragraphs[0]
            ph.text = str(card_title)
            ph.font.name = "Calibri"
            ph.font.size = Pt(15)
            ph.font.bold = True
            ph.font.color.rgb = BLUE
            y_cur += 0.38

        tb = slide.shapes.add_textbox(
            Inches(left + 0.22),
            Inches(y_cur),
            Inches(width - 0.38),
            Inches(max(0.5, height - (y_cur - top) - 0.12)),
        )
        tf = tb.text_frame
        tf.word_wrap = True
        tf.margin_left = 0
        tf.margin_right = 0
        tf.margin_top = 0

        font_sz = 14.0 if len(bullets) <= 3 else (13.0 if len(bullets) <= 5 else 11.5)
        for idx, b_txt in enumerate(bullets):
            p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
            p.space_after = Pt(7)
            p.line_spacing = 1.15
            # Zero naive truncation: render Neon's pre-condensed bullets verbatim!
            p.text = f"▪  {str(b_txt).strip()}"
            p.font.name = "Calibri"
            p.font.size = Pt(font_sz)
            p.font.color.rgb = SLATE_DARK

    def _add_styled_table(slide, left, top, width, height, headers: List[str], rows: List[List[str]]):
        n_rows = len(rows) + 1
        n_cols = len(headers)
        tbl_shape = slide.shapes.add_table(n_rows, n_cols, Inches(left), Inches(top), Inches(width), Inches(height))
        tbl = tbl_shape.table
        hdr_font = 12 if n_cols <= 4 else 11
        cell_font = 11.5 if len(rows) <= 5 else 10.5

        for c_idx, h_val in enumerate(headers):
            cell = tbl.cell(0, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = NAVY
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = cell.text_frame.paragraphs[0]
            p.text = str(h_val)
            p.font.name = "Calibri"
            p.font.size = Pt(hdr_font)
            p.font.bold = True
            p.font.color.rgb = WHITE

        for r_idx, row in enumerate(rows, start=1):
            bg = WHITE if r_idx % 2 == 1 else ROW_ALT
            for c_idx, val in enumerate(row):
                cell = tbl.cell(r_idx, c_idx)
                cell.fill.solid()
                cell.fill.fore_color.rgb = bg
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                p = cell.text_frame.paragraphs[0]
                p.text = str(val)
                p.font.name = "Calibri"
                p.font.size = Pt(cell_font)
                p.font.bold = (c_idx == 0)
                p.font.color.rgb = BLUE if c_idx == 0 else SLATE_DARK

    def _add_cards_row(slide, cards_slice: List[Dict[str, Any]], top: float = 1.4, height: float = 5.5):
        n_cards = len(cards_slice)
        margin_x = 0.5
        gap = 0.28
        usable_w = 13.333 - 2 * margin_x - gap * max(0, n_cards - 1)
        card_w = usable_w / max(1, n_cards)

        for idx, card in enumerate(cards_slice):
            cx = margin_x + idx * (card_w + gap)
            _add_rect(slide, cx, top, card_w, height, WHITE, BORDER, 1.0)
            card_title_txt = str(card.get("title") or f"Card {idx + 1}").strip()
            hdr_h = 0.56 if len(card_title_txt) > 30 else 0.46
            _add_rect(slide, cx, top, card_w, hdr_h, BLUE)
            tb_h = slide.shapes.add_textbox(Inches(cx + 0.14), Inches(top + 0.05), Inches(card_w - 0.28), Inches(hdr_h - 0.08))
            tf_h = tb_h.text_frame
            tf_h.word_wrap = True
            tf_h.margin_left = 0
            tf_h.margin_right = 0
            tf_h.margin_top = 0
            tf_h.margin_bottom = 0
            ph = tf_h.paragraphs[0]
            ph.text = card_title_txt
            ph.font.name = "Calibri"
            ph.font.size = Pt(12.0 if len(card_title_txt) > 32 else 13.0)
            ph.font.bold = True
            ph.font.color.rgb = WHITE

            tb_b = slide.shapes.add_textbox(Inches(cx + 0.15), Inches(top + hdr_h + 0.08), Inches(card_w - 0.30), Inches(height - hdr_h - 0.16))
            tf_b = tb_b.text_frame
            tf_b.word_wrap = True
            tf_b.margin_left = 0
            tf_b.margin_right = 0
            tf_b.margin_top = 0
            tf_b.margin_bottom = 0

            card_items = [str(it).strip() for it in (card.get("items") or []) if str(it).strip()]
            if card.get("body"):
                card_items.insert(0, str(card["body"]).strip())

            total_chars = sum(len(t) for t in card_items)
            if height < 4.4:
                c_font = 10.5 if total_chars <= 220 else (9.5 if total_chars <= 360 else 8.8)
                sp_after = 3.5 if total_chars > 220 else 4.5
                ln_space = 1.08
            else:
                c_font = 11.5 if (len(card_items) <= 5 and total_chars <= 320) else (10.5 if total_chars <= 460 else 9.5)
                sp_after = 4.5 if total_chars > 320 else 5.5
                ln_space = 1.12

            for i_idx, item_txt in enumerate(card_items):
                p = tf_b.paragraphs[0] if i_idx == 0 else tf_b.add_paragraph()
                p.space_after = Pt(sp_after)
                p.line_spacing = ln_space
                p.text = f"▪  {item_txt}"
                p.font.name = "Calibri"
                p.font.size = Pt(c_font)
                p.font.color.rgb = SLATE_DARK

    # Compile slides strictly in 1..N order
    for sl in slides_spec:
        sn = int(sl.get("slide_number") or 0)
        mod_obj = mod_map.get(sl.get("module_id"), {})
        mod_label = (
            f"Module {mod_obj.get('id')} • {mod_obj.get('name')}"
            if mod_obj.get("name")
            else ""
        )
        title_txt = str(sl.get("title") or f"Slide {sn}").strip()
        layout_type = str(sl.get("layout_type") or "bullets").strip()
        bullets = [str(b).strip() for b in (sl.get("bullets") or []) if str(b).strip()]
        table_spec = sl.get("table")
        chart_png = slide_charts.get(sn)
        raw_img_path = (slide_images_map or {}).get(sn) if isinstance(slide_images_map, dict) else None
        if not raw_img_path:
            raw_img_path = sl.get("image_path")
        slide_image_path = str(raw_img_path).strip() if (raw_img_path and os.path.isfile(str(raw_img_path))) else ""
        slide_image_caption = str(
            sl.get("image_caption")
            or (sl.get("image_spec", {}).get("caption") if isinstance(sl.get("image_spec"), dict) else "")
            or ""
        ).strip()
        cards = sl.get("cards") or []
        notes = str(sl.get("speaker_notes") or "").strip()

        slide = prs.slides.add_slide(blank_layout)

        if sn == 1 or layout_type == "title_roadmap":
            _add_rect(slide, 0, 0, 13.333, 7.5, NAVY)
            _add_rect(slide, 0, 1.85, 13.333, 0.07, TEAL)

            if audience:
                tb_a = slide.shapes.add_textbox(Inches(0.6), Inches(0.32), Inches(11.5), Inches(0.35))
                pa = tb_a.text_frame.paragraphs[0]
                pa.text = audience.upper()
                pa.font.name = "Calibri"
                pa.font.size = Pt(12)
                pa.font.bold = True
                pa.font.color.rgb = LIGHT_TEAL

            tb_t = slide.shapes.add_textbox(Inches(0.6), Inches(0.68), Inches(12.1), Inches(1.1))
            tf_t = tb_t.text_frame
            tf_t.word_wrap = True
            pt = tf_t.paragraphs[0]
            pt.text = deck_title
            pt.font.name = "Calibri"
            pt.font.size = Pt(30)
            pt.font.bold = True
            pt.font.color.rgb = WHITE
            psub = tf_t.add_paragraph()
            psub.text = deck_subtitle or title_txt
            psub.font.name = "Calibri"
            psub.font.size = Pt(16)
            psub.font.color.rgb = LIGHT_TEAL

            # Programmatic module roadmap derived strictly from spec["modules"]!
            roadmap_lines = [
                f"Module {m.get('id')} (Slides {m.get('slide_start')}–{m.get('slide_end')}): {m.get('name')}"
                for m in modules
                if isinstance(m, dict)
            ]

            if chart_png and bullets:
                _add_bullet_card(slide, 0.6, 2.1, 6.2, 2.35, bullets, card_title="Key Overview")
                _add_bullet_card(slide, 0.6, 4.6, 6.2, 2.35, roadmap_lines or ["Curriculum Overview"], card_title="Curriculum Roadmap")
                _add_rect(slide, 7.05, 2.1, 5.68, 4.85, WHITE, BORDER, 1.0)
                slide.shapes.add_picture(chart_png, Inches(7.15), Inches(2.4), width=Inches(5.48))
            elif slide_image_path:
                _add_bullet_card(slide, 0.6, 2.1, 6.2, 2.35, bullets or [deck_subtitle or title_txt], card_title="Key Overview")
                _add_bullet_card(slide, 0.6, 4.6, 6.2, 2.35, roadmap_lines or ["Curriculum Overview"], card_title="Curriculum Roadmap")
                _add_rect(slide, 7.05, 2.1, 5.68, 4.85, WHITE, BORDER, 1.0)
                ix, iy, iw, ih = _fit_picture_box(slide_image_path, 7.18, 2.22, 5.42, 4.35)
                slide.shapes.add_picture(slide_image_path, Inches(ix), Inches(iy), width=Inches(iw), height=Inches(ih))
                if slide_image_caption:
                    cap_tb = slide.shapes.add_textbox(Inches(7.18), Inches(6.62), Inches(5.42), Inches(0.28))
                    cp = cap_tb.text_frame.paragraphs[0]
                    cp.alignment = PP_ALIGN.CENTER
                    cp.text = slide_image_caption[:90]
                    cp.font.name = "Calibri"
                    cp.font.size = Pt(9.5)
                    cp.font.italic = True
                    cp.font.color.rgb = SLATE_MUTED
            elif bullets and roadmap_lines:
                _add_bullet_card(slide, 0.6, 2.15, 6.0, 4.75, bullets, card_title="Session Objectives")
                _add_bullet_card(slide, 6.85, 2.15, 5.88, 4.75, roadmap_lines, card_title="Curriculum Roadmap")
            else:
                _add_bullet_card(slide, 0.6, 2.15, 12.13, 4.75, roadmap_lines or bullets, card_title="Curriculum Roadmap")

            f_r = slide.shapes.add_textbox(Inches(11.3), Inches(7.05), Inches(1.4), Inches(0.3))
            pfr = f_r.text_frame.paragraphs[0]
            pfr.alignment = PP_ALIGN.RIGHT
            pfr.text = f"1 / {total_slides}"
            pfr.font.name = "Calibri"
            pfr.font.size = Pt(11)
            pfr.font.color.rgb = LIGHT_TEAL

        elif cards:
            _add_header_footer(slide, sn, mod_label, title_txt)
            if bullets:
                _add_bullet_card(slide, 0.5, 1.38, 12.33, 1.35, bullets[:2])
                _add_cards_row(slide, cards[:3], top=2.88, height=4.05)
            else:
                _add_cards_row(slide, cards[:3], top=1.4, height=5.5)

            # Auto-split > 3 cards onto clean "(Cont.)" continuation slides rather than overflowing!
            if len(cards) > 3:
                for chunk_start in range(3, len(cards), 3):
                    cont_slide = prs.slides.add_slide(blank_layout)
                    _add_header_footer(cont_slide, sn, mod_label, f"{title_txt} (Cont.)")
                    _add_cards_row(cont_slide, cards[chunk_start:chunk_start + 3], top=1.4, height=5.5)
                    if notes:
                        cont_slide.notes_slide.notes_text_frame.text = notes

        elif chart_png and table_spec:
            _add_header_footer(slide, sn, mod_label, title_txt)
            if bullets:
                _add_bullet_card(slide, 0.5, 1.4, 6.4, 2.35, bullets, card_title="Key Points")
                _add_styled_table(slide, 0.5, 3.9, 6.4, 3.0, table_spec["headers"], table_spec["rows"])
            else:
                _add_styled_table(slide, 0.5, 1.4, 6.4, 5.5, table_spec["headers"], table_spec["rows"])
            _add_rect(slide, 7.1, 1.4, 5.73, 5.5, WHITE, BORDER, 1.0)
            slide.shapes.add_picture(chart_png, Inches(7.2), Inches(1.85), width=Inches(5.53))

        elif chart_png:
            _add_header_footer(slide, sn, mod_label, title_txt)
            _add_bullet_card(slide, 0.5, 1.4, 6.35, 5.5, bullets, card_title="Key Takeaways")
            _add_rect(slide, 7.05, 1.4, 5.78, 5.5, WHITE, BORDER, 1.0)
            slide.shapes.add_picture(chart_png, Inches(7.15), Inches(1.9), width=Inches(5.58))

        elif slide_image_path:
            _add_header_footer(slide, sn, mod_label, title_txt)
            if bullets:
                _add_bullet_card(slide, 0.5, 1.4, 5.95, 5.5, bullets, card_title="Key Takeaways")
                _add_rect(slide, 6.65, 1.4, 6.18, 5.5, WHITE, BORDER, 1.0)
                cap_reserve = 0.34 if slide_image_caption else 0.0
                ix, iy, iw, ih = _fit_picture_box(slide_image_path, 6.78, 1.54, 5.92, 5.22 - cap_reserve)
                slide.shapes.add_picture(slide_image_path, Inches(ix), Inches(iy), width=Inches(iw), height=Inches(ih))
                if slide_image_caption:
                    cap_tb = slide.shapes.add_textbox(Inches(6.78), Inches(6.50), Inches(5.92), Inches(0.32))
                    cp = cap_tb.text_frame.paragraphs[0]
                    cp.alignment = PP_ALIGN.CENTER
                    cp.text = slide_image_caption[:110]
                    cp.font.name = "Calibri"
                    cp.font.size = Pt(10)
                    cp.font.italic = True
                    cp.font.color.rgb = SLATE_MUTED
            else:
                _add_rect(slide, 0.6, 1.4, 12.13, 5.5, WHITE, BORDER, 1.0)
                cap_reserve = 0.36 if slide_image_caption else 0.0
                ix, iy, iw, ih = _fit_picture_box(slide_image_path, 0.78, 1.54, 11.77, 5.22 - cap_reserve)
                slide.shapes.add_picture(slide_image_path, Inches(ix), Inches(iy), width=Inches(iw), height=Inches(ih))
                if slide_image_caption:
                    cap_tb = slide.shapes.add_textbox(Inches(0.78), Inches(6.50), Inches(11.77), Inches(0.32))
                    cp = cap_tb.text_frame.paragraphs[0]
                    cp.alignment = PP_ALIGN.CENTER
                    cp.text = slide_image_caption[:140]
                    cp.font.name = "Calibri"
                    cp.font.size = Pt(10.5)
                    cp.font.italic = True
                    cp.font.color.rgb = SLATE_MUTED

        elif table_spec:
            _add_header_footer(slide, sn, mod_label, title_txt)
            if bullets:
                _add_bullet_card(slide, 0.5, 1.4, 12.33, 2.15, bullets, card_title=table_spec.get("title") or "Clinical Key Points")
                _add_styled_table(slide, 0.5, 3.72, 12.33, 3.2, table_spec["headers"], table_spec["rows"])
            else:
                _add_styled_table(slide, 0.5, 1.4, 12.33, 5.5, table_spec["headers"], table_spec["rows"])

        else:
            _add_header_footer(slide, sn, mod_label, title_txt)
            _add_bullet_card(slide, 0.5, 1.4, 12.33, 5.5, bullets, card_title="Key Takeaways")

        if notes:
            slide.notes_slide.notes_text_frame.text = notes

    os.makedirs(os.path.dirname(os.path.abspath(out_pptx_path)), exist_ok=True)
    prs.save(out_pptx_path)
    return out_pptx_path, rendered_pngs, chart_issues


def compile_docx_handout_from_spec(
    spec: Dict[str, Any],
    out_docx_path: str,
) -> str:
    """
    Deterministically compiles a concise, print-ready `.docx` audience handout derived
    EXCLUSIVELY from `spec["handout_sections"]` and `spec["canonical_facts"]`.
    Zero invention from model parametric memory.
    """
    import docx
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement, parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Inches, Pt, RGBColor

    meta = spec.get("metadata") or {}
    deck_title = str(meta.get("title") or "Quick-Reference Handout").strip()
    audience = str(meta.get("audience") or "").strip()
    guidelines = str(meta.get("guidelines_version") or "").strip()
    handout_sections = spec.get("handout_sections") or []
    canonical_facts = spec.get("canonical_facts") or {}

    doc = docx.Document()
    for section in doc.sections:
        section.top_margin = Inches(0.55)
        section.bottom_margin = Inches(0.55)
        section.left_margin = Inches(0.6)
        section.right_margin = Inches(0.6)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(9.5)

    # Banner Title
    p_title = doc.add_paragraph()
    p_title.paragraph_format.space_after = Pt(2)
    r_title = p_title.add_run(f"{deck_title} — Quick-Reference Handout")
    r_title.bold = True
    r_title.font.size = Pt(15)
    r_title.font.color.rgb = RGBColor(11, 37, 69)

    sub_parts = [p for p in (audience, guidelines) if p]
    if sub_parts:
        p_sub = doc.add_paragraph()
        p_sub.paragraph_format.space_after = Pt(6)
        r_sub = p_sub.add_run("  |  ".join(sub_parts))
        r_sub.font.size = Pt(9.5)
        r_sub.font.color.rgb = RGBColor(0, 128, 128)
        r_sub.bold = True

    def _shade_cell(cell, hex_color: str):
        shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>')
        cell._tc.get_or_add_tcPr().append(shading)

    def _add_doc_table(headers: List[str], rows: List[List[str]]):
        tbl = doc.add_table(rows=len(rows) + 1, cols=len(headers))
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        tbl.style = "Table Grid"
        for c_i, h in enumerate(headers):
            cell = tbl.cell(0, c_i)
            _shade_cell(cell, "0B2545")
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(2)
            run = p.add_run(str(h))
            run.bold = True
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor(255, 255, 255)
        for r_i, row in enumerate(rows, start=1):
            bg_hex = "FFFFFF" if r_i % 2 == 1 else "EEF4F9"
            for c_i, val in enumerate(row):
                cell = tbl.cell(r_i, c_i)
                _shade_cell(cell, bg_hex)
                p = cell.paragraphs[0]
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.space_after = Pt(2)
                run = p.add_run(str(val))
                run.font.size = Pt(8.8)
                if c_i == 0:
                    run.bold = True
                    run.font.color.rgb = RGBColor(19, 64, 116)
        spacer = doc.add_paragraph()
        spacer.paragraph_format.space_before = Pt(0)
        spacer.paragraph_format.space_after = Pt(4)

    for sec in handout_sections:
        if not isinstance(sec, dict):
            continue
        p_h = doc.add_paragraph()
        p_h.paragraph_format.space_before = Pt(6)
        p_h.paragraph_format.space_after = Pt(2)
        r_h = p_h.add_run(str(sec.get("title") or "Section"))
        r_h.bold = True
        r_h.font.size = Pt(11.5)
        r_h.font.color.rgb = RGBColor(19, 64, 116)

        if sec.get("summary"):
            p_s = doc.add_paragraph(str(sec["summary"]).strip())
            p_s.paragraph_format.space_after = Pt(3)

        section_rules = sec.get("rules") or sec.get("bullets") or sec.get("items") or []
        for rule in section_rules:
            pr = doc.add_paragraph(style="List Bullet")
            pr.paragraph_format.space_before = Pt(0)
            pr.paragraph_format.space_after = Pt(2)
            rr = pr.add_run(str(rule).strip())
            rr.font.size = Pt(9.2)

        section_tables: List[Dict[str, Any]] = []
        raw_tables = sec.get("tables")
        if isinstance(raw_tables, list):
            section_tables.extend([t for t in raw_tables if isinstance(t, dict)])
        elif isinstance(raw_tables, dict):
            section_tables.append(raw_tables)
        single_tbl = sec.get("table")
        if isinstance(single_tbl, dict):
            section_tables.append(single_tbl)

        for tbl_obj in section_tables:
            if isinstance(tbl_obj, dict) and tbl_obj.get("headers") and tbl_obj.get("rows"):
                if tbl_obj.get("title"):
                    pt = doc.add_paragraph()
                    pt.paragraph_format.space_before = Pt(3)
                    pt.paragraph_format.space_after = Pt(2)
                    rt = pt.add_run(str(tbl_obj["title"]))
                    rt.bold = True
                    rt.font.size = Pt(9.5)
                    rt.font.color.rgb = RGBColor(0, 128, 128)
                _add_doc_table(tbl_obj["headers"], tbl_obj["rows"])

    # If handout_sections did not explicitly list a canonical thresholds table, append one compactly
    if canonical_facts and not handout_sections:
        p_h = doc.add_paragraph()
        r_h = p_h.add_run("Canonical Reference Thresholds")
        r_h.bold = True
        r_h.font.size = Pt(11.5)
        _add_doc_table(
            ["Parameter", "Canonical Value"],
            [[k.replace("_", " ").title(), str(v)] for k, v in canonical_facts.items()],
        )

    # Embed conceptual AI visuals generated for the deck (respecting max_doc_images cap)
    slide_visuals = [
        (
            int(sl.get("slide_number") or idx),
            str(sl.get("image_path") or "").strip(),
            str(
                sl.get("image_caption")
                or (sl.get("image_spec", {}).get("caption") if isinstance(sl.get("image_spec"), dict) else "")
                or sl.get("title")
                or ""
            ).strip(),
        )
        for idx, sl in enumerate(spec.get("slides") or [], start=1)
        if isinstance(sl, dict) and sl.get("image_path") and os.path.isfile(str(sl.get("image_path")))
    ]
    if slide_visuals:
        from docx.enum.text import WD_ALIGN_PARAGRAPH as _WDA
        p_vis = doc.add_paragraph()
        p_vis.paragraph_format.space_before = Pt(8)
        p_vis.paragraph_format.space_after = Pt(4)
        rv = p_vis.add_run("Visual Reference Diagrams")
        rv.bold = True
        rv.font.size = Pt(11.5)
        rv.font.color.rgb = RGBColor(19, 64, 116)
        for sn_v, img_fp_v, cap_v in slide_visuals[:6]:
            try:
                p_img = doc.add_paragraph()
                p_img.alignment = _WDA.CENTER
                p_img.paragraph_format.space_before = Pt(4)
                p_img.paragraph_format.space_after = Pt(2)
                w_in = 5.6
                try:
                    from PIL import Image
                    with Image.open(img_fp_v) as im:
                        iw, ih = im.size
                    if iw > 0 and ih > 0 and (5.6 * ih / iw) > 3.6:
                        w_in = 3.6 * iw / ih
                except Exception:
                    pass
                p_img.add_run().add_picture(img_fp_v, width=Inches(max(1.5, min(5.8, w_in))))
                if cap_v:
                    pc = doc.add_paragraph()
                    pc.alignment = _WDA.CENTER
                    pc.paragraph_format.space_after = Pt(6)
                    rc = pc.add_run(f"Figure (Slide {sn_v}): {cap_v}")
                    rc.italic = True
                    rc.font.size = Pt(8.8)
                    rc.font.color.rgb = RGBColor(71, 85, 105)
            except Exception:
                pass

    os.makedirs(os.path.dirname(os.path.abspath(out_docx_path)), exist_ok=True)
    doc.save(out_docx_path)
    return out_docx_path


def compile_presentation_bundle(
    lecture_spec_path: str,
    *,
    job_id: str = "",
    build_pptx: bool = True,
    build_docx: bool = True,
    mirror_to_data_dirs: bool = True,
    dossier_path: Optional[str] = None,
    create_new_copy: bool = False,
    genai_client: Any = None,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    End-to-end deterministic compilation + zero-token validation from `lecture_spec.json`.
    Writes all artifacts under `get_outputs_dir(job_id)` and validates before returning.
    - By default (`create_new_copy=False`), updates the existing `.pptx`/`.docx` for this job/title
      **in place** (avoiding duplicate timestamped drafts during Visual QA repairs or single-slide fixes).
    - When `create_new_copy=True`, writes a fresh timestamped copy so the original file stays untouched.
    """
    if not lecture_spec_path or not os.path.isfile(lecture_spec_path):
        return {
            "status": "error",
            "passed": False,
            "error": f"lecture_spec.json not found: {lecture_spec_path}",
        }

    with open(lecture_spec_path, "r", encoding="utf-8") as f:
        spec = json.load(f)

    pre_val = validate_lecture_spec(spec)
    if not pre_val["passed"]:
        return {
            "status": "validation_failed",
            "passed": False,
            "phase": "lecture_spec",
            "validation": pre_val,
            "error": pre_val["summary"],
        }

    meta = spec.get("metadata") or {}
    slug = _slugify(meta.get("title") or "presentation")
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    resolved_job_id = job_id.strip() or slug[:36]
    job_dir = get_outputs_dir(resolved_job_id)
    charts_dir = os.path.join(job_dir, "charts")
    os.makedirs(charts_dir, exist_ok=True)

    # Preserve version tag (e.g. '_v2', '_v3') from job_id if not already part of the slug
    ver_m = re.search(r"(_v\d+)$", resolved_job_id.lower())
    ver_suffix = ver_m.group(1) if (ver_m and not slug.lower().endswith(ver_m.group(1))) else ""
    stable_base = f"{slug}{ver_suffix}"

    # Ensure a copy of lecture_spec.json lives inside outputs/<job_id>/
    canonical_spec_path = os.path.join(job_dir, "lecture_spec.json")
    if os.path.abspath(lecture_spec_path) != os.path.abspath(canonical_spec_path):
        shutil.copy2(lecture_spec_path, canonical_spec_path)

    pptx_path = None
    docx_path = None
    chart_pngs: List[str] = []
    generated_images: List[Dict[str, Any]] = []
    compile_issues: List[Dict[str, Any]] = []

    # Generate optional conceptual AI visuals for slides carrying `image_spec` (and no `chart_spec`)
    try:
        from core.image_gen import generate_slide_visuals_for_spec, get_image_gen_settings
        img_cfg = get_image_gen_settings(config)
        has_image_specs = any(
            isinstance(sl, dict)
            and isinstance(sl.get("image_spec"), dict)
            and str(sl["image_spec"].get("prompt") or "").strip()
            and not (isinstance(sl.get("chart_spec"), dict) and sl["chart_spec"].get("series"))
            and not (sl.get("image_path") and os.path.isfile(str(sl.get("image_path"))))
            for sl in (spec.get("slides") or [])
        )
        if img_cfg["doc_images_enabled"] and has_image_specs:
            eff_client = genai_client
            if eff_client is None:
                from core.manifest_indexer import resolve_gemini_client
                eff_client = resolve_gemini_client()
            if eff_client is not None:
                images_dir = os.path.join(job_dir, "images")
                generated_images = generate_slide_visuals_for_spec(
                    eff_client,
                    spec,
                    images_dir,
                    cfg=config,
                )
    except Exception as img_exc:
        logger.warning("[DOC_COMPILER] Optional AI slide visual step skipped: %s", img_exc)

    if build_pptx:
        if create_new_copy:
            target_pptx = os.path.join(job_dir, f"{ts}_{stable_base}.pptx")
        else:
            target_pptx = os.path.join(job_dir, f"{stable_base}.pptx")
        pptx_path, chart_pngs, chart_iss = compile_pptx_from_spec(spec, target_pptx, charts_dir)
        compile_issues.extend(chart_iss)

    if build_docx and (spec.get("handout_sections") or spec.get("canonical_facts")):
        if create_new_copy:
            target_docx = os.path.join(job_dir, f"{ts}_{stable_base}_Handout.docx")
        else:
            target_docx = os.path.join(job_dir, f"{stable_base}_Handout.docx")
        docx_path = compile_docx_handout_from_spec(spec, target_docx)

    post_val = validate_compiled_artifacts(
        spec,
        pptx_path=pptx_path,
        docx_path=docx_path,
        chart_pngs=chart_pngs,
        dossier_path=dossier_path,
    )
    if compile_issues:
        post_val["errors"] = list(compile_issues) + list(post_val.get("errors") or [])
        post_val["passed"] = len(post_val["errors"]) == 0
        post_val["status"] = "pass" if post_val["passed"] else "fail"

    mirrored_pptx = None
    mirrored_docx = None
    if post_val["passed"] and mirror_to_data_dirs:
        if pptx_path and os.path.isfile(pptx_path):
            pptx_dir = user_data_path("data", "pptx")
            os.makedirs(pptx_dir, exist_ok=True)
            mirrored_pptx = os.path.join(pptx_dir, os.path.basename(pptx_path))
            shutil.copy2(pptx_path, mirrored_pptx)
        if docx_path and os.path.isfile(docx_path):
            docx_dir = user_data_path("data", "docx")
            os.makedirs(docx_dir, exist_ok=True)
            mirrored_docx = os.path.join(docx_dir, os.path.basename(docx_path))
            shutil.copy2(docx_path, mirrored_docx)

    logger.info(
        "[DOC_COMPILER] job=%s passed=%s pptx=%s docx=%s charts=%d errors=%d",
        resolved_job_id,
        post_val["passed"],
        os.path.basename(pptx_path) if pptx_path else "none",
        os.path.basename(docx_path) if docx_path else "none",
        len(chart_pngs),
        len(post_val.get("errors") or []),
    )
    return {
        "status": "success" if post_val["passed"] else "validation_failed",
        "passed": post_val["passed"],
        "job_id": resolved_job_id,
        "job_dir": job_dir,
        "lecture_spec_path": canonical_spec_path,
        "pptx_path": mirrored_pptx or pptx_path,
        "output_pptx_path": pptx_path,
        "docx_path": mirrored_docx or docx_path,
        "output_docx_path": docx_path,
        "chart_pngs": chart_pngs,
        "generated_images": generated_images,
        "validation": post_val,
    }


def compile_markdown_to_docx(
    title: str,
    markdown_content: str,
    output_dir: Optional[str] = None,
    filename: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Compiles general-purpose structured Markdown (policy proposals, research reports, briefs)
    into a styled, print-ready portrait `.docx` file in `data/docx/` (or `output_dir`).
    """
    clean_md = str(markdown_content or "").strip()
    if not clean_md:
        return {"status": "error", "message": "Cannot compile empty Markdown content to DOCX."}

    import docx
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement, parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Inches, Pt, RGBColor

    target_dir = os.path.abspath(output_dir) if output_dir else os.path.abspath(user_data_path("data", "docx"))
    os.makedirs(target_dir, exist_ok=True)

    clean_title = re.sub(r"[\r\n\t]+", " ", str(title or "Document")).strip() or "Document"
    if filename:
        base_fn = os.path.basename(str(filename).strip())
        if not base_fn.lower().endswith(".docx"):
            base_fn += ".docx"
        safe_fn = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base_fn).strip("._ ") or "Document.docx"
    else:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", clean_title).strip("._")[:64] or "Document"
        safe_fn = f"{ts}_{safe_stem}.docx"

    out_path = os.path.join(target_dir, safe_fn)

    doc = docx.Document()
    for section in doc.sections:
        section.page_width = Inches(8.5)
        section.page_height = Inches(11.0)
        section.top_margin = Inches(0.85)
        section.bottom_margin = Inches(0.85)
        section.left_margin = Inches(0.85)
        section.right_margin = Inches(0.85)
        section.different_first_page_header_footer = False

        # Subtle header with document title
        hdr = section.header
        hp = hdr.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hr = hp.add_run(clean_title)
        hr.font.name = "Calibri"
        hr.font.size = Pt(8.5)
        hr.font.color.rgb = RGBColor(100, 116, 139)

        # Footer with generated date & XML PAGE field
        ftr = section.footer
        fp = ftr.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        fr_lbl = fp.add_run(f"Generated {datetime.datetime.now().strftime('%Y-%m-%d')}   |   Page ")
        fr_lbl.font.name = "Calibri"
        fr_lbl.font.size = Pt(8.5)
        fr_lbl.font.color.rgb = RGBColor(100, 116, 139)
        fld_run = fp.add_run()
        fld_run.font.name = "Calibri"
        fld_run.font.size = Pt(8.5)
        fld_run.font.color.rgb = RGBColor(100, 116, 139)
        fld_char1 = OxmlElement("w:fldChar")
        fld_char1.set(qn("w:fldCharType"), "begin")
        instr_text = OxmlElement("w:instrText")
        instr_text.set(qn("xml:space"), "preserve")
        instr_text.text = "PAGE"
        fld_char2 = OxmlElement("w:fldChar")
        fld_char2.set(qn("w:fldCharType"), "separate")
        fld_char3 = OxmlElement("w:fldChar")
        fld_char3.set(qn("w:fldCharType"), "end")
        fld_run._r.append(fld_char1)
        fld_run._r.append(instr_text)
        fld_run._r.append(fld_char2)
        fld_run._r.append(fld_char3)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(10.5)
    normal_style.font.color.rgb = RGBColor(30, 41, 59)

    NAVY = RGBColor(27, 54, 93)      # #1B365D
    SLATE_BLUE = RGBColor(44, 82, 130)  # #2C5282
    MUTED = RGBColor(100, 116, 139)
    BODY = RGBColor(30, 41, 59)

    _INLINE_TOKEN_RE = re.compile(
        r"(\*\*[^*\n]+?\*\*|__[^_\n]+?__|`[^`\n]+?`|\*[^*\n]+?\*|\[([^\]\n]+?)\]\((https?://[^\s)]+)\))"
    )

    def _add_formatted_runs(
        paragraph,
        text: str,
        *,
        base_size_pt: float = 10.5,
        base_color: RGBColor = BODY,
        base_bold: bool = False,
        base_italic: bool = False,
    ) -> None:
        pos = 0
        for m in _INLINE_TOKEN_RE.finditer(text):
            if m.start() > pos:
                r = paragraph.add_run(text[pos:m.start()])
                r.font.name = "Calibri"
                r.font.size = Pt(base_size_pt)
                r.font.color.rgb = base_color
                r.bold = base_bold
                r.italic = base_italic
            tok = m.group(0)
            if (tok.startswith("**") and tok.endswith("**")) or (tok.startswith("__") and tok.endswith("__")):
                r = paragraph.add_run(tok[2:-2])
                r.font.name = "Calibri"
                r.font.size = Pt(base_size_pt)
                r.font.color.rgb = base_color
                r.bold = True
                r.italic = base_italic
            elif tok.startswith("`") and tok.endswith("`"):
                r = paragraph.add_run(tok[1:-1])
                r.font.name = "Consolas"
                r.font.size = Pt(max(8.5, base_size_pt - 1.0))
                r.font.color.rgb = RGBColor(15, 23, 42)
                r.bold = base_bold
            elif tok.startswith("*") and tok.endswith("*"):
                r = paragraph.add_run(tok[1:-1])
                r.font.name = "Calibri"
                r.font.size = Pt(base_size_pt)
                r.font.color.rgb = base_color
                r.bold = base_bold
                r.italic = True
            elif m.group(2) is not None and m.group(3) is not None:
                r_lbl = paragraph.add_run(m.group(2))
                r_lbl.font.name = "Calibri"
                r_lbl.font.size = Pt(base_size_pt)
                r_lbl.font.color.rgb = SLATE_BLUE
                r_lbl.underline = True
                r_url = paragraph.add_run(f" ({m.group(3)})")
                r_url.font.name = "Calibri"
                r_url.font.size = Pt(max(8.5, base_size_pt - 1.0))
                r_url.font.color.rgb = MUTED
            pos = m.end()
        if pos < len(text):
            r = paragraph.add_run(text[pos:])
            r.font.name = "Calibri"
            r.font.size = Pt(base_size_pt)
            r.font.color.rgb = base_color
            r.bold = base_bold
            r.italic = base_italic

    def _set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 110, right: int = 110) -> None:
        tcPr = cell._tc.get_or_add_tcPr()
        tcMar = OxmlElement("w:tcMar")
        for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
            node = OxmlElement(f"w:{side}")
            node.set(qn("w:w"), str(val))
            node.set(qn("w:type"), "dxa")
            tcMar.append(node)
        tcPr.append(tcMar)

    def _set_table_borders(tbl) -> None:
        tblPr = tbl._tbl.tblPr
        borders = parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            '<w:top w:val="single" w:sz="6" w:space="0" w:color="CBD5E1"/>'
            '<w:bottom w:val="single" w:sz="8" w:space="0" w:color="1B365D"/>'
            '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
            '<w:left w:val="none"/><w:right w:val="none"/><w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
            '</w:tblBorders>'
        )
        tblPr.append(borders)

    def _add_styled_markdown_table(table_lines: List[str]) -> None:
        parsed_rows: List[List[str]] = []
        for raw_ln in table_lines:
            stripped = raw_ln.strip()
            if stripped.startswith("|"):
                stripped = stripped[1:]
            if stripped.endswith("|"):
                stripped = stripped[:-1]
            cells = [c.strip() for c in stripped.split("|")]
            parsed_rows.append(cells)

        # Drop GFM separator row (e.g. |---|---|)
        if len(parsed_rows) >= 2 and all(re.match(r"^:?-{2,}:?$", c or "-") for c in parsed_rows[1]):
            headers = parsed_rows[0]
            data_rows = parsed_rows[2:]
        else:
            headers = parsed_rows[0]
            data_rows = parsed_rows[1:]

        ncols = max(len(headers), max((len(r) for r in data_rows), default=0))
        if ncols <= 0:
            return

        tbl = doc.add_table(rows=len(data_rows) + 1, cols=ncols)
        tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
        _set_table_borders(tbl)

        for c_i in range(ncols):
            h_txt = headers[c_i] if c_i < len(headers) else ""
            cell = tbl.cell(0, c_i)
            shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="1B365D"/>')
            cell._tc.get_or_add_tcPr().append(shading)
            _set_cell_margins(cell, top=90, bottom=90, left=110, right=110)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(1)
            _add_formatted_runs(
                p,
                h_txt.replace("<br>", "\n").replace("<br/>", "\n"),
                base_size_pt=9.5,
                base_color=RGBColor(255, 255, 255),
                base_bold=True,
            )

        for r_i, row in enumerate(data_rows, start=1):
            bg_hex = "FFFFFF" if r_i % 2 == 1 else "F4F7FA"
            for c_i in range(ncols):
                val = row[c_i] if c_i < len(row) else ""
                cell = tbl.cell(r_i, c_i)
                shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{bg_hex}"/>')
                cell._tc.get_or_add_tcPr().append(shading)
                _set_cell_margins(cell, top=75, bottom=75, left=110, right=110)
                p = cell.paragraphs[0]
                p.paragraph_format.space_before = Pt(1)
                p.paragraph_format.space_after = Pt(1)
                _add_formatted_runs(
                    p,
                    val.replace("<br>", "\n").replace("<br/>", "\n"),
                    base_size_pt=9.2,
                    base_color=BODY,
                    base_bold=(c_i == 0),
                )

        spacer = doc.add_paragraph()
        spacer.paragraph_format.space_before = Pt(0)
        spacer.paragraph_format.space_after = Pt(4)

    def _add_heading_para(level: int, text: str) -> None:
        p = doc.add_paragraph()
        p.paragraph_format.keep_with_next = True
        if level == 1:
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(4)
            pBdr = parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="12" w:space="4" w:color="1B365D"/></w:pBdr>')
            p._p.get_or_add_pPr().append(pBdr)
            _add_formatted_runs(p, text, base_size_pt=17.5, base_color=NAVY, base_bold=True)
        elif level == 2:
            p.paragraph_format.space_before = Pt(12)
            p.paragraph_format.space_after = Pt(4)
            pBdr = parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="2" w:color="CBD5E1"/></w:pBdr>')
            p._p.get_or_add_pPr().append(pBdr)
            _add_formatted_runs(p, text, base_size_pt=13.5, base_color=NAVY, base_bold=True)
        elif level == 3:
            p.paragraph_format.space_before = Pt(9)
            p.paragraph_format.space_after = Pt(3)
            _add_formatted_runs(p, text, base_size_pt=11.5, base_color=SLATE_BLUE, base_bold=True)
        else:
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(2)
            _add_formatted_runs(p, text, base_size_pt=10.5, base_color=SLATE_BLUE, base_bold=True)

    lines = clean_md.splitlines()
    first_nonempty = next((ln.strip() for ln in lines if ln.strip()), "")
    if not first_nonempty.startswith("# "):
        _add_heading_para(1, clean_title)
        p_meta = doc.add_paragraph()
        p_meta.paragraph_format.space_after = Pt(8)
        r_meta = p_meta.add_run(f"Prepared {datetime.datetime.now().strftime('%B %d, %Y')}")
        r_meta.font.size = Pt(9.5)
        r_meta.font.color.rgb = MUTED
        r_meta.italic = True

    idx = 0
    n_lines = len(lines)
    while idx < n_lines:
        raw_ln = lines[idx]
        stripped = raw_ln.strip()

        if not stripped:
            idx += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            idx += 1
            code_lines: List[str] = []
            while idx < n_lines and not lines[idx].strip().startswith("```"):
                code_lines.append(lines[idx])
                idx += 1
            if idx < n_lines:
                idx += 1
            cp = doc.add_paragraph()
            cp.paragraph_format.left_indent = Inches(0.2)
            cp.paragraph_format.right_indent = Inches(0.2)
            cp.paragraph_format.space_before = Pt(4)
            cp.paragraph_format.space_after = Pt(6)
            shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="F1F5F9"/>')
            cp._p.get_or_add_pPr().append(shd)
            cr = cp.add_run("\n".join(code_lines))
            cr.font.name = "Consolas"
            cr.font.size = Pt(9.0)
            cr.font.color.rgb = RGBColor(15, 23, 42)
            continue

        # Horizontal rule
        if re.match(r"^(?:-{3,}|\*{3,}|_{3,})$", stripped):
            hr_p = doc.add_paragraph()
            hr_p.paragraph_format.space_before = Pt(4)
            hr_p.paragraph_format.space_after = Pt(6)
            pBdr = parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="1" w:color="CBD5E1"/></w:pBdr>')
            hr_p._p.get_or_add_pPr().append(pBdr)
            idx += 1
            continue

        # Headings
        hm = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            _add_heading_para(lvl, hm.group(2).strip())
            idx += 1
            continue

        # Standalone Markdown image ![Caption](path)
        im_m = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", stripped)
        if im_m:
            alt_text = im_m.group(1).strip()
            raw_img_ref = im_m.group(2).strip()
            resolved_img = _resolve_local_image_path(raw_img_ref, base_dir=base_dir or target_dir)
            if resolved_img:
                try:
                    w_in = 5.8
                    try:
                        from PIL import Image
                        with Image.open(resolved_img) as pil_im:
                            iw, ih = pil_im.size
                        if iw > 0 and ih > 0 and (5.8 * ih / iw) > 4.2:
                            w_in = 4.2 * iw / ih
                    except Exception:
                        pass
                    img_p = doc.add_paragraph()
                    img_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    img_p.paragraph_format.space_before = Pt(8)
                    img_p.paragraph_format.space_after = Pt(3)
                    img_p.add_run().add_picture(resolved_img, width=Inches(max(1.5, min(6.0, w_in))))
                    if alt_text:
                        cap_p = doc.add_paragraph()
                        cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        cap_p.paragraph_format.space_before = Pt(0)
                        cap_p.paragraph_format.space_after = Pt(8)
                        cap_r = cap_p.add_run(alt_text)
                        cap_r.italic = True
                        cap_r.font.name = "Calibri"
                        cap_r.font.size = Pt(9.2)
                        cap_r.font.color.rgb = MUTED
                except Exception as pic_err:
                    logger.warning("[DOC_COMPILER] Failed embedding image '%s': %s", resolved_img, pic_err)
            idx += 1
            continue

        # Pipe table block
        if "|" in stripped and idx + 1 < n_lines and "|" in lines[idx + 1]:
            tbl_lines: List[str] = []
            while idx < n_lines and "|" in lines[idx].strip() and lines[idx].strip():
                tbl_lines.append(lines[idx])
                idx += 1
            _add_styled_markdown_table(tbl_lines)
            continue

        # Blockquote block
        if stripped.startswith(">"):
            bq_parts: List[str] = []
            while idx < n_lines and lines[idx].strip().startswith(">"):
                bq_parts.append(re.sub(r"^>\s?", "", lines[idx].strip()))
                idx += 1
            bq_p = doc.add_paragraph()
            bq_p.paragraph_format.left_indent = Inches(0.25)
            bq_p.paragraph_format.right_indent = Inches(0.15)
            bq_p.paragraph_format.space_before = Pt(4)
            bq_p.paragraph_format.space_after = Pt(6)
            pPr = bq_p._p.get_or_add_pPr()
            pPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="F4F7FA"/>'))
            pPr.append(parse_xml(f'<w:pBdr {nsdecls("w")}><w:left w:val="single" w:sz="18" w:space="8" w:color="2C5282"/></w:pBdr>'))
            _add_formatted_runs(bq_p, " ".join(bq_parts), base_size_pt=10.0, base_color=SLATE_BLUE, base_italic=True)
            continue

        # Bullet list items (support basic nesting via leading spaces)
        bm = re.match(r"^(\s*)[-*+]\s+(.+)$", raw_ln)
        if bm:
            indent_lvl = min(2, len(bm.group(1)) // 2)
            bp = doc.add_paragraph(style="List Bullet")
            bp.paragraph_format.space_before = Pt(1)
            bp.paragraph_format.space_after = Pt(2.5)
            if indent_lvl > 0:
                bp.paragraph_format.left_indent = Inches(0.25 + 0.22 * indent_lvl)
            _add_formatted_runs(bp, bm.group(2).strip(), base_size_pt=10.2)
            idx += 1
            continue

        # Numbered list items
        nm = re.match(r"^(\s*)(\d+[.)])\s+(.+)$", raw_ln)
        if nm:
            indent_lvl = min(2, len(nm.group(1)) // 2)
            np_p = doc.add_paragraph()
            np_p.paragraph_format.left_indent = Inches(0.25 + 0.22 * indent_lvl)
            np_p.paragraph_format.first_line_indent = Inches(-0.18)
            np_p.paragraph_format.space_before = Pt(1)
            np_p.paragraph_format.space_after = Pt(2.5)
            num_run = np_p.add_run(f"{nm.group(2)} ")
            num_run.bold = True
            num_run.font.name = "Calibri"
            num_run.font.size = Pt(10.2)
            num_run.font.color.rgb = NAVY
            _add_formatted_runs(np_p, nm.group(3).strip(), base_size_pt=10.2)
            idx += 1
            continue

        # Standard paragraph (collect contiguous non-structural lines)
        para_lines = [stripped]
        idx += 1
        while idx < n_lines:
            nxt = lines[idx]
            nxt_s = nxt.strip()
            if (
                not nxt_s
                or nxt_s.startswith(("#", ">", "```"))
                or re.match(r"^(?:-{3,}|\*{3,}|_{3,})$", nxt_s)
                or re.match(r"^\s*[-*+]\s+", nxt)
                or re.match(r"^\s*\d+[.)]\s+", nxt)
                or re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", nxt_s)
                or ("|" in nxt_s and idx + 1 < n_lines and "|" in lines[idx + 1])
            ):
                break
            para_lines.append(nxt_s)
            idx += 1

        para = doc.add_paragraph()
        para.paragraph_format.space_before = Pt(0)
        para.paragraph_format.space_after = Pt(5.5)
        para.paragraph_format.line_spacing = 1.15
        _add_formatted_runs(para, " ".join(para_lines), base_size_pt=10.5)

    doc.save(out_path)
    word_count = len(clean_md.split())
    return {
        "status": "success",
        "file_path": out_path,
        "filename": safe_fn,
        "word_count": word_count,
        "char_count": len(clean_md),
    }
