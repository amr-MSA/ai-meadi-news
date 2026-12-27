"""Cloudflare Workers AI FLUX.2 [dev] image generation."""

import base64
import os
import requests

from config import CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN

MODEL_ID = "@cf/black-forest-labs/flux-2-dev"
API_URL = "https://api.cloudflare.com/client/v4/accounts/{}/ai/run/{}"


def build_editorial_prompt(title, summary):
    # Avoid fabricated documentary imagery, logos, readable text, and real-person likenesses.
    context = f"News topic: {title}. Context: {summary[:700]}"
    return (
        "Create a premium editorial technology illustration for a serious Arabic technology news channel. "
        "Use a cinematic, sophisticated visual metaphor based on the following news context, not a literal reenactment. "
        "Photorealistic materials, refined composition, strong focal point, realistic lighting, restrained dark navy "
        "and graphite palette with subtle electric cyan accents. No text, no letters, no numbers, no logos, no watermarks, "
        "no UI screenshots, no identifiable real people, and do not imply this is an actual documentary photograph. "
        "Landscape 4:3 composition. Context: " + context
    )


def generate_editorial_image(title, summary):
    if not CLOUDFLARE_API_TOKEN or not CLOUDFLARE_ACCOUNT_ID:
        return None
    endpoint = API_URL.format(CLOUDFLARE_ACCOUNT_ID, MODEL_ID)
    response = requests.post(
        endpoint,
        headers={"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}"},
        files=[
            ("prompt", (None, build_editorial_prompt(title, summary))),
            ("steps", (None, "25")),
            ("width", (None, "1024")),
            ("height", (None, "768")),
        ],
        timeout=180,
    )
    response.raise_for_status()
    payload = response.json()
    image_value = (payload.get("result") or {}).get("image")
    if not image_value:
        raise RuntimeError("Cloudflare FLUX.2 response did not contain result.image")
    return base64.b64decode(image_value)
