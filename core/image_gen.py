"""
core/image_gen.py - Native Gemini AI Image Generation Service for Soleneth.

Provides:
- Settings resolution (`get_image_gen_settings`) with bounds clamping
- Safe single-image generation (`generate_image_file`) using `google.genai`
  `GenerateContentConfig(response_modalities=["TEXT", "IMAGE"], image_config=ImageConfig(...))`
  wrapped inside `api_feature_context("image_generation", ...)`
- Markdown placeholder resolution (`resolve_markdown_image_placeholders`) for
  Dossiers and Word Docs (`<!-- IMAGE: prompt | caption -->`)
- Slide visual generation (`generate_slide_visuals_for_spec`) for PowerPoint
  decks (`slide["image_spec"]`), skipping slides that already use quantitative
  300-DPI matplotlib charts (`chart_spec`).
"""

from __future__ import annotations

import base64
import os
import re
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

from core.api_telemetry import api_feature_context
from core.logger import get_logger

logger = get_logger("ImageGen")

DEFAULT_IMAGE_MODEL = "gemini-nano-banana-3"
VALID_RESOLUTIONS = ("1K", "2K", "4K")
VALID_ASPECT_RATIOS = (
    "1:1",
    "2:3",
    "3:2",
    "3:4",
    "4:3",
    "4:5",
    "5:4",
    "9:16",
    "16:9",
    "21:9",
)

IMAGE_PLACEHOLDER_RE = re.compile(
    r"<!--\s*IMAGE:\s*(.+?)\s*-->",
    re.IGNORECASE | re.DOTALL,
)

_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def _clamp_int(val: Any, default_v: int, lo: int, hi: int) -> int:
    try:
        n = int(round(float(val)))
    except (TypeError, ValueError):
        n = default_v
    return max(lo, min(hi, n))


def get_image_gen_settings(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Reads and normalizes image generation preferences from config (or config.json)."""
    if cfg is None:
        try:
            from core.config_manager import load_config
            cfg = load_config() or {}
        except Exception:
            cfg = {}
    api_cfg = cfg.get("api") if isinstance(cfg.get("api"), dict) else {}

    raw_model = (
        cfg.get("image_model_endpoint")
        or api_cfg.get("image_model_id")
        or DEFAULT_IMAGE_MODEL
    )
    model_id = str(raw_model).strip()
    if not model_id or model_id.lower() == "custom":
        model_id = DEFAULT_IMAGE_MODEL

    raw_res = str(
        cfg.get("image_resolution")
        or api_cfg.get("image_resolution")
        or "1K"
    ).strip().upper()
    resolution = raw_res if raw_res in VALID_RESOLUTIONS else "1K"

    if "chat_images_enabled" in cfg:
        chat_enabled = bool(cfg.get("chat_images_enabled"))
    elif "chat_images_enabled" in api_cfg:
        chat_enabled = bool(api_cfg.get("chat_images_enabled"))
    else:
        chat_enabled = False

    if "doc_images_enabled" in cfg:
        doc_enabled = bool(cfg.get("doc_images_enabled"))
    elif "doc_images_enabled" in api_cfg:
        doc_enabled = bool(api_cfg.get("doc_images_enabled"))
    else:
        doc_enabled = True

    raw_max_doc = cfg["max_doc_images"] if "max_doc_images" in cfg else api_cfg.get("max_doc_images", 3)
    raw_max_pptx = cfg["max_pptx_images"] if "max_pptx_images" in cfg else api_cfg.get("max_pptx_images", 5)

    return {
        "model_id": model_id,
        "resolution": resolution,
        "chat_images_enabled": chat_enabled,
        "doc_images_enabled": doc_enabled,
        "max_doc_images": _clamp_int(raw_max_doc, 3, 1, 8),
        "max_pptx_images": _clamp_int(raw_max_pptx, 5, 1, 12),
    }


def _normalize_aspect_ratio(raw_ratio: Any) -> str:
    ratio = str(raw_ratio or "16:9").strip()
    return ratio if ratio in VALID_ASPECT_RATIOS else "16:9"


def _normalize_resolution(raw_res: Any, fallback: str = "1K") -> str:
    res = str(raw_res or fallback or "1K").strip().upper()
    if res in VALID_RESOLUTIONS:
        return res
    return fallback if fallback in VALID_RESOLUTIONS else "1K"


def _sanitize_prefix(prefix: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", str(prefix or "visual")).strip("_")
    return cleaned[:32] or "visual"


def extract_image_bytes_from_response(response: Any) -> Tuple[Optional[bytes], str, str]:
    """
    Extracts `(image_bytes, mime_type, accompanying_text)` from a `google.genai`
    `generate_content` response containing multimodal image output.
    """
    if response is None:
        return None, "image/png", ""

    parts: List[Any] = []
    candidates = getattr(response, "candidates", None) or []
    for cand in candidates:
        content = getattr(cand, "content", None)
        cand_parts = getattr(content, "parts", None) or []
        parts.extend(cand_parts)

    if not parts:
        direct_parts = getattr(response, "parts", None) or []
        parts.extend(direct_parts)

    img_bytes: Optional[bytes] = None
    mime_type = "image/png"
    text_chunks: List[str] = []

    for part in parts:
        text_val = getattr(part, "text", None)
        if text_val and isinstance(text_val, str) and text_val.strip():
            text_chunks.append(text_val.strip())
        inline_data = getattr(part, "inline_data", None)
        if inline_data is not None and img_bytes is None:
            raw_data = getattr(inline_data, "data", None)
            if isinstance(raw_data, (bytes, bytearray)) and raw_data:
                img_bytes = bytes(raw_data)
                mime_type = str(getattr(inline_data, "mime_type", None) or "image/png").strip().lower()
            elif isinstance(raw_data, str) and raw_data.strip():
                try:
                    img_bytes = base64.b64decode(raw_data.strip())
                    mime_type = str(getattr(inline_data, "mime_type", None) or "image/png").strip().lower()
                except Exception:
                    pass

    return img_bytes, (mime_type or "image/png"), "\n".join(text_chunks).strip()


def generate_image_file(
    client: Any,
    prompt: str,
    output_dir: str,
    *,
    model_id: Optional[str] = None,
    aspect_ratio: str = "16:9",
    image_size: Optional[str] = None,
    filename_prefix: str = "visual",
    sub_action: str = "chat_image",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Generates an AI image using Gemini's native image endpoint and writes it to `output_dir`.
    Returns a structured dict with `status`, `file_path`, `filename`, `mime_type`,
    `data_url`, `model`, `image_size`, `aspect_ratio`, and `caption_note`.
    """
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        return {"status": "error", "message": "Image prompt cannot be empty."}
    if client is None:
        return {"status": "error", "message": "GenAI client is unavailable for image generation."}

    settings = get_image_gen_settings(cfg)
    eff_model = str(model_id or settings["model_id"] or DEFAULT_IMAGE_MODEL).strip()
    if not eff_model or eff_model.lower() == "custom":
        eff_model = DEFAULT_IMAGE_MODEL
    eff_res = _normalize_resolution(image_size, fallback=settings["resolution"])
    eff_ratio = _normalize_aspect_ratio(aspect_ratio)

    try:
        from google.genai import types as gtypes

        gen_cfg = gtypes.GenerateContentConfig(
            response_modalities=["TEXT", "IMAGE"],
            image_config=gtypes.ImageConfig(
                aspect_ratio=eff_ratio,
                image_size=eff_res,
            ),
        )

        with api_feature_context("image_generation", sub_action):
            response = client.models.generate_content(
                model=eff_model,
                contents=clean_prompt,
                config=gen_cfg,
            )

        img_bytes, mime_type, caption_note = extract_image_bytes_from_response(response)
        if not img_bytes:
            return {
                "status": "error",
                "message": f"Model '{eff_model}' returned no image bytes for prompt.",
                "model": eff_model,
            }

        ext = _MIME_TO_EXT.get(mime_type, ".png")
        os.makedirs(output_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        rand_hex = secrets.token_hex(2)
        filename = f"{_sanitize_prefix(filename_prefix)}_{stamp}_{rand_hex}{ext}"
        file_path = os.path.join(output_dir, filename)

        with open(file_path, "wb") as f:
            f.write(img_bytes)

        b64_data = base64.b64encode(img_bytes).decode("ascii")
        data_url = f"data:{mime_type};base64,{b64_data}"

        logger.info(
            "[IMAGE_GEN] Saved %s (%s, %s, %d bytes) via %s [%s]",
            file_path,
            eff_ratio,
            eff_res,
            len(img_bytes),
            eff_model,
            sub_action,
        )
        return {
            "status": "success",
            "file_path": file_path,
            "filename": filename,
            "mime_type": mime_type,
            "data_url": data_url,
            "model": eff_model,
            "image_size": eff_res,
            "aspect_ratio": eff_ratio,
            "caption_note": caption_note,
            "byte_size": len(img_bytes),
        }
    except Exception as exc:
        logger.warning("[IMAGE_GEN] Generation failed (%s, %s): %s", eff_model, sub_action, exc)
        return {"status": "error", "message": str(exc), "model": eff_model}


def _parse_placeholder_fields(inner_text: str) -> Tuple[str, str, str]:
    """
    Parses `prompt | caption | aspect_ratio` from inside `<!-- IMAGE: ... -->`.
    Only `prompt` is required; `caption` defaults to a concise excerpt of `prompt`
    and `aspect_ratio` defaults to `'16:9'`.
    """
    raw = str(inner_text or "").strip()
    parts = [p.strip() for p in raw.split("|")]
    prompt = parts[0] if parts else ""
    caption = parts[1] if len(parts) >= 2 and parts[1] else ""
    aspect_ratio = parts[2] if len(parts) >= 3 and parts[2] else "16:9"

    if not caption and prompt:
        words = prompt.split()
        caption = " ".join(words[:12]) + ("…" if len(words) > 12 else "")

    # Strip characters that could break Markdown alt syntax
    caption = re.sub(r"[\r\n\[\]]+", " ", caption).strip()
    return prompt, caption, _normalize_aspect_ratio(aspect_ratio)


def resolve_markdown_image_placeholders(
    client: Any,
    markdown_text: str,
    images_dir: str,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    max_images: Optional[int] = None,
    relative_prefix: str = "images",
    sub_action: str = "doc_visual",
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Replaces `<!-- IMAGE: prompt | caption | aspect_ratio -->` markers in Markdown
    with generated local PNGs referenced as standard `![Caption](images/file.png)`.
    Respects `doc_images_enabled` and `max_doc_images` cap; strips excess or failed markers cleanly.
    """
    text = str(markdown_text or "")
    if not text or not IMAGE_PLACEHOLDER_RE.search(text):
        return text, []

    settings = get_image_gen_settings(cfg)
    if not settings["doc_images_enabled"] or client is None:
        cleaned = IMAGE_PLACEHOLDER_RE.sub("", text)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned, []

    cap = _clamp_int(max_images, settings["max_doc_images"], 0, 20) if max_images is not None else settings["max_doc_images"]
    generated: List[Dict[str, Any]] = []
    rel_pref = str(relative_prefix or "images").strip().strip("/\\").replace("\\", "/")

    def _replace_match(match: re.Match) -> str:
        if len(generated) >= cap:
            return ""
        prompt, caption, ratio = _parse_placeholder_fields(match.group(1))
        if not prompt:
            return ""
        res = generate_image_file(
            client,
            prompt,
            images_dir,
            model_id=settings["model_id"],
            aspect_ratio=ratio,
            image_size=settings["resolution"],
            filename_prefix=f"fig_{len(generated) + 1:02d}",
            sub_action=sub_action,
            cfg=cfg,
        )
        if res.get("status") != "success":
            logger.warning("[IMAGE_GEN] Skipping failed dossier placeholder '%s': %s", caption, res.get("message"))
            return ""
        record = {
            "file_path": res["file_path"],
            "filename": res["filename"],
            "caption": caption,
            "prompt": prompt,
            "aspect_ratio": res["aspect_ratio"],
            "image_size": res["image_size"],
            "model": res["model"],
        }
        generated.append(record)
        rel_path = f"{rel_pref}/{res['filename']}" if rel_pref else res["filename"]
        return f"\n\n![{caption}]({rel_path})\n\n"

    resolved = IMAGE_PLACEHOLDER_RE.sub(_replace_match, text)
    resolved = re.sub(r"\n{3,}", "\n\n", resolved)
    return resolved, generated


def generate_slide_visuals_for_spec(
    client: Any,
    spec: Dict[str, Any],
    images_dir: str,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    max_images: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Inspects `spec["slides"]` for optional `image_spec` dicts (skipping any slide
    that already defines a quantitative `chart_spec`), generates PNGs up to `max_pptx_images`,
    and populates `slide["image_path"]` in place.
    """
    if not isinstance(spec, dict):
        return []

    settings = get_image_gen_settings(cfg)
    if not settings["doc_images_enabled"] or client is None:
        return []

    cap = _clamp_int(max_images, settings["max_pptx_images"], 0, 30) if max_images is not None else settings["max_pptx_images"]
    generated: List[Dict[str, Any]] = []

    for idx, slide in enumerate(spec.get("slides") or [], start=1):
        if len(generated) >= cap:
            break
        if not isinstance(slide, dict):
            continue
        # Preserve quantitative 300-DPI matplotlib charts whenever chart_spec exists
        if isinstance(slide.get("chart_spec"), dict) and slide["chart_spec"].get("series"):
            continue
        existing_img = str(slide.get("image_path") or "").strip()
        if existing_img and os.path.isfile(existing_img):
            continue
        img_spec = slide.get("image_spec")
        if not isinstance(img_spec, dict):
            continue
        prompt = str(img_spec.get("prompt") or "").strip()
        if not prompt:
            continue

        slide_num = int(slide.get("slide_number") or idx)
        caption = str(img_spec.get("caption") or slide.get("title") or f"Slide {slide_num} Visual").strip()
        ratio = _normalize_aspect_ratio(img_spec.get("aspect_ratio") or "16:9")

        res = generate_image_file(
            client,
            prompt,
            images_dir,
            model_id=settings["model_id"],
            aspect_ratio=ratio,
            image_size=settings["resolution"],
            filename_prefix=f"slide_{slide_num:02d}",
            sub_action="pptx_visual",
            cfg=cfg,
        )
        if res.get("status") != "success":
            logger.warning("[IMAGE_GEN] Slide %d visual failed: %s", slide_num, res.get("message"))
            continue

        slide["image_path"] = res["file_path"]
        slide.setdefault("image_caption", caption)
        generated.append({
            "slide_number": slide_num,
            "file_path": res["file_path"],
            "filename": res["filename"],
            "caption": caption,
            "prompt": prompt,
            "aspect_ratio": res["aspect_ratio"],
            "image_size": res["image_size"],
            "model": res["model"],
        })

    return generated
