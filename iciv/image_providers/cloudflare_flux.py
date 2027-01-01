"""Free cloud image generation via Cloudflare Workers AI (FLUX.2 Klein 4B -> FLUX.1 Schnell)."""

from __future__ import annotations

import base64
import io
import logging
import os
import re
from pathlib import Path

import httpx
from PIL import Image, ImageOps

from .base import ImageProvider, ImageQuotaUnavailable, ProviderUnavailable

logger = logging.getLogger(__name__)

PRIMARY_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
FALLBACK_MODEL = "@cf/black-forest-labs/flux-1-schnell"

_ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "1:1": (1024, 1024),
    "4:3": (1024, 768),
    "9:16": (768, 1024),
    "16:9": (1024, 576),
}


def _clean_fact_prompt(raw_prompt: str) -> str:
    """Keep prompt tightly focused on the visual phenomenon, free of text/watermarks."""
    text = re.sub(r"\s+", " ", (raw_prompt or "").strip())
    suffix = (
        " Crisp stylized 2.5D editorial science illustration, dramatic electric cyan and warm gold "
        "rim lighting on deep matte charcoal background, ultra-sharp focal subject, "
        "no text, no letters, no numbers, no labels, no watermarks, no captions."
    )
    if "no text" in text.lower():
        return text[:900]
    return f"{text[:700].rstrip('.')}.{suffix}"


class CloudflareFluxProvider(ImageProvider):
    """Generates bespoke fact illustrations using Cloudflare Workers AI free tier."""

    def __init__(
        self,
        account_id: str | None = None,
        api_token: str | None = None,
        *,
        models: tuple[str, ...] = (PRIMARY_MODEL, FALLBACK_MODEL),
        timeout_sec: float = 60.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.account_id = (account_id if account_id is not None else os.getenv("CLOUDFLARE_ACCOUNT_ID", "")).strip()
        self.api_token = (api_token if api_token is not None else os.getenv("CLOUDFLARE_API_TOKEN", "")).strip()
        self.models = models
        self.timeout_sec = timeout_sec
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_sec)

    @property
    def configured(self) -> bool:
        return bool(self.account_id and self.api_token)

    def _endpoint(self, model: str) -> str:
        return f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}/ai/run/{model}"

    def _decode_response(self, resp: httpx.Response) -> Image.Image:
        ctype = (resp.headers.get("content-type") or "").lower()
        if ctype.startswith("image/"):
            return Image.open(io.BytesIO(resp.content)).convert("RGB")
        payload = resp.json()
        if not payload.get("success", True):
            raise RuntimeError(f"Cloudflare API error payload: {payload.get('errors') or payload}")
        result = payload.get("result") or {}
        b64_img = result.get("image") if isinstance(result, dict) else None
        if not b64_img:
            raise RuntimeError("Cloudflare response did not include result.image base64 data.")
        return Image.open(io.BytesIO(base64.b64decode(b64_img))).convert("RGB")

    def generate(
        self,
        prompt: str,
        ref_image_path: Path,  # Unused: Axiom is composited live on top of fact cards.
        aspect_ratio: str,
        out_path: Path,
    ) -> str:
        if not self.configured:
            raise ProviderUnavailable(
                "CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN are not set."
            )
        target_w, target_h = _ASPECT_SIZES.get(aspect_ratio, (1024, 768))
        final_prompt = _clean_fact_prompt(prompt)
        headers = {"Authorization": f"Bearer {self.api_token}"}

        last_err: Exception | None = None
        for model in self.models:
            url = self._endpoint(model)
            try:
                if "flux-2" in model:
                    # FLUX.2 Klein on Workers AI accepts multipart/form-data fields.
                    resp = self._client.post(
                        url,
                        headers=headers,
                        files={
                            "prompt": (None, final_prompt),
                            "width": (None, str(target_w)),
                            "height": (None, str(target_h)),
                        },
                    )
                    if resp.status_code in (400, 415):
                        # Fallback to JSON schema if endpoint expects application/json.
                        resp = self._client.post(
                            url,
                            headers={**headers, "Content-Type": "application/json"},
                            json={"prompt": final_prompt, "width": target_w, "height": target_h},
                        )
                else:
                    resp = self._client.post(
                        url,
                        headers={**headers, "Content-Type": "application/json"},
                        json={"prompt": final_prompt, "steps": 6},
                    )

                if resp.status_code == 429:
                    raise ImageQuotaUnavailable(
                        f"Cloudflare Workers AI daily quota exceeded on {model} (HTTP 429)."
                    )
                if resp.status_code in (401, 403):
                    raise ProviderUnavailable(
                        f"Cloudflare Workers AI authentication failed (HTTP {resp.status_code})."
                    )
                if resp.status_code >= 400:
                    last_err = RuntimeError(f"{model} returned HTTP {resp.status_code}: {resp.text[:240]}")
                    logger.warning("[CloudflareFlux] %s", last_err)
                    continue

                img = self._decode_response(resp)
                img = ImageOps.fit(img, (target_w, target_h), method=Image.Resampling.LANCZOS)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                img.save(out_path, format="PNG")
                logger.info("[CloudflareFlux] Generated %dx%d via %s -> %s", target_w, target_h, model, out_path.name)
                return f"cloudflare:{model}"
            except (ImageQuotaUnavailable, ProviderUnavailable):
                raise
            except Exception as exc:
                last_err = exc
                logger.warning("[CloudflareFlux] Attempt failed on %s: %s", model, exc)

        raise ProviderUnavailable(f"All Cloudflare FLUX models failed: {last_err}")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()
