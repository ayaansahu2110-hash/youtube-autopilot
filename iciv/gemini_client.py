"""Google GenAI SDK wrapper for structured JSON, Vision QC, and native image generation.

Uses the Google GenAI SDK with an API key or explicitly configured Vertex AI.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from PIL import Image
from pydantic import BaseModel

from iciv.config import ICIVSettings, get_settings

logger = logging.getLogger(__name__)
TModel = TypeVar("TModel", bound=BaseModel)


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def _is_retryable_status(exc: Exception) -> bool:
    msg = str(exc).lower()
    # Daily quota exhaustion will not recover on a 1.5s retry; skip to next model immediately.
    if "perday" in msg or "per day" in msg:
        return False
    code = getattr(exc, "code", None)
    if code in {408, 429, 500, 502, 503, 504}:
        return True
    return any(tok in msg for tok in ("429", "503", "overloaded", "unavailable", "timeout"))


def _is_schema_complexity_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "too many states for serving" in msg or "constraint that has too many states" in msg


def _should_try_next_model(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code in {400, 403, 404, 429, 500, 502, 503, 504}:
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "not found",
            "not supported",
            "permission",
            "quota",
            "rate limit",
            "resource_exhausted",
            "unavailable",
            "overloaded",
            "404",
            "429",
            "503",
        )
    )


def vertex_enabled() -> bool:
    return os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower() in {"true", "1", "yes"}


def image_quota_error(exc: Exception) -> bool:
    return str(getattr(exc, "code", "")) == "429" or bool(
        re.search(
            r"\b429\b|\blimit[\x22']?\s*[:=]\s*[\x22']?0\b|RESOURCE_EXHAUSTED", str(exc), re.I
        )
    )


class GeminiClient:
    """Resilient client with model fallback chains across text, vision, and image generation."""

    def __init__(self, settings: ICIVSettings | None = None):
        self.settings = settings or get_settings()
        if vertex_enabled():
            project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
            if not project:
                raise ValueError("Set GOOGLE_CLOUD_PROJECT for Vertex AI.")
            self.client = genai.Client(
                vertexai=True,
                project=project,
                location=os.getenv("GOOGLE_CLOUD_LOCATION") or "global",
            )
        else:
            self.client = genai.Client(api_key=self.settings.require_gemini_key())

    def generate_structured(
        self,
        *,
        prompt: str,
        response_schema: type[TModel],
        system_instruction: str | None = None,
        temperature: float = 0.7,
        models: tuple[str, ...] | None = None,
        prefer_json_schema_prompt: bool = False,
    ) -> tuple[TModel, str]:
        """Generate a validated Pydantic object using Gemini structured JSON output."""
        model_chain = models or self.settings.text_models
        last_error: Exception | None = None

        for model in model_chain:
            use_native_schema = not prefer_json_schema_prompt
            for attempt in range(2):
                try:
                    config_kwargs: dict = {
                        "response_mime_type": "application/json",
                    }
                    contents = prompt
                    if use_native_schema:
                        config_kwargs["response_schema"] = response_schema
                    else:
                        schema_json = json.dumps(
                            response_schema.model_json_schema(), ensure_ascii=False
                        )
                        contents = (
                            f"{prompt}\n\n"
                            "Return ONLY a valid JSON object strictly matching this JSON Schema:\n"
                            f"{schema_json}"
                        )
                    if system_instruction:
                        config_kwargs["system_instruction"] = system_instruction
                    # Some newer Gemini 3 preview models ignore/reject temperature tuning.
                    if not model.startswith("gemini-3"):
                        config_kwargs["temperature"] = temperature

                    resp = self.client.models.generate_content(
                        model=model,
                        contents=contents,
                        config=types.GenerateContentConfig(**config_kwargs),
                    )
                    parsed = getattr(resp, "parsed", None)
                    if isinstance(parsed, response_schema):
                        return parsed, model

                    text = (getattr(resp, "text", None) or "").strip()
                    if not text:
                        raise RuntimeError(f"Model {model} returned empty structured output.")
                    data = json.loads(_strip_json_fences(text))
                    return response_schema.model_validate(data), model
                except (genai_errors.APIError, RuntimeError, ValueError, OSError) as exc:
                    last_error = exc
                    logger.warning(
                        "Structured generation failed on %s (attempt %d, native_schema=%s): %s",
                        model,
                        attempt + 1,
                        use_native_schema,
                        exc,
                    )
                    if use_native_schema and _is_schema_complexity_error(exc):
                        use_native_schema = False
                        continue
                    if attempt == 0 and _is_retryable_status(exc):
                        time.sleep(1.5)
                        continue
                    if _should_try_next_model(exc):
                        break
                    raise

        raise RuntimeError(
            f"All Gemini text models failed ({', '.join(model_chain)}). Last error: {last_error}"
        )

    def generate_vision_structured(
        self,
        *,
        prompt: str,
        image_paths: list[Path],
        response_schema: type[TModel],
        system_instruction: str | None = None,
        models: tuple[str, ...] | None = None,
    ) -> tuple[TModel, str]:
        """Run Gemini Vision over one or more local images and parse into a Pydantic schema."""
        model_chain = models or self.settings.vision_models
        contents: list = [prompt]
        for path in image_paths:
            if not path.exists():
                raise FileNotFoundError(f"Vision input image not found: {path}")
            raw_bytes = path.read_bytes()
            mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
            contents.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime))

        last_error: Exception | None = None
        for model in model_chain:
            use_native_schema = True
            for attempt in range(2):
                try:
                    config_kwargs: dict = {
                        "response_mime_type": "application/json",
                    }
                    req_contents = list(contents)
                    if use_native_schema:
                        config_kwargs["response_schema"] = response_schema
                    else:
                        schema_json = json.dumps(
                            response_schema.model_json_schema(), ensure_ascii=False
                        )
                        req_contents[0] = (
                            f"{prompt}\n\n"
                            "Return ONLY a valid JSON object strictly matching this JSON Schema:\n"
                            f"{schema_json}"
                        )
                    if system_instruction:
                        config_kwargs["system_instruction"] = system_instruction

                    resp = self.client.models.generate_content(
                        model=model,
                        contents=req_contents,
                        config=types.GenerateContentConfig(**config_kwargs),
                    )
                    parsed = getattr(resp, "parsed", None)
                    if isinstance(parsed, response_schema):
                        return parsed, model

                    text = (getattr(resp, "text", None) or "").strip()
                    if not text:
                        raise RuntimeError(f"Vision model {model} returned empty output.")
                    data = json.loads(_strip_json_fences(text))
                    return response_schema.model_validate(data), model
                except (genai_errors.APIError, RuntimeError, ValueError, OSError) as exc:
                    last_error = exc
                    logger.warning(
                        "Vision QC failed on %s (attempt %d, native_schema=%s): %s",
                        model,
                        attempt + 1,
                        use_native_schema,
                        exc,
                    )
                    if use_native_schema and _is_schema_complexity_error(exc):
                        use_native_schema = False
                        continue
                    if attempt == 0 and _is_retryable_status(exc):
                        time.sleep(1.5)
                        continue
                    if _should_try_next_model(exc):
                        break
                    raise

        raise RuntimeError(
            f"All Gemini vision models failed ({', '.join(model_chain)}). Last error: {last_error}"
        )

    def generate_image(
        self,
        *,
        prompt: str,
        reference_image_path: Path | None = None,
        aspect_ratio: str = "9:16",
        models: tuple[str, ...] | None = None,
    ) -> tuple[bytes, str]:
        """Generate an image via Gemini native multimodal image model, optionally with a reference image."""
        model_chain = models or self.settings.image_models
        contents: list = []
        if reference_image_path is not None:
            if not reference_image_path.exists():
                raise FileNotFoundError(
                    f"Reference image not found for image generation: {reference_image_path}"
                )
            ref_bytes = reference_image_path.read_bytes()
            ref_mime = (
                "image/png" if reference_image_path.suffix.lower() == ".png" else "image/jpeg"
            )
            contents.append(types.Part.from_bytes(data=ref_bytes, mime_type=ref_mime))
        contents.append(prompt)

        last_error: Exception | None = None
        for model in model_chain:
            for attempt in range(2):
                try:
                    config = types.GenerateContentConfig(
                        response_modalities=["IMAGE"],
                        image_config=types.ImageConfig(aspect_ratio=aspect_ratio),
                    )
                    resp = self.client.models.generate_content(
                        model=model,
                        contents=contents,
                        config=config,
                    )
                    image_bytes = _extract_image_bytes(resp)
                    if not image_bytes:
                        raise RuntimeError(f"Model {model} returned no image bytes.")
                    return _normalize_png(image_bytes), model
                except (genai_errors.APIError, RuntimeError, ValueError, OSError) as exc:
                    if image_quota_error(exc):
                        from iciv.image_providers.base import ImageQuotaUnavailable

                        raise ImageQuotaUnavailable("Gemini image quota unavailable.") from exc
                    last_error = exc
                    logger.warning(
                        "Image generation failed on %s (attempt %d): %s",
                        model,
                        attempt + 1,
                        exc,
                    )
                    if attempt == 0 and _is_retryable_status(exc):
                        time.sleep(2.0)
                        continue
                    if _should_try_next_model(exc):
                        break
                    raise

        raise RuntimeError(
            f"All Gemini image models failed ({', '.join(model_chain)}). Last error: {last_error}"
        )


def _extract_image_bytes(response: object) -> bytes | None:
    """Pull inline image bytes from a google-genai GenerateContentResponse."""
    candidates = getattr(response, "candidates", None) or []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            inline_data = getattr(part, "inline_data", None)
            if inline_data is not None:
                data = getattr(inline_data, "data", None)
                if isinstance(data, bytes) and len(data) > 256:
                    return data
    return None


def _normalize_png(raw_bytes: bytes) -> bytes:
    """Re-encode raw image bytes into a clean RGBA/RGB PNG."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG", optimize=True)
        return buf.getvalue()
