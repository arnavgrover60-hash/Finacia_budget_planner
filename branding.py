"""
Client branding
===============
Lets each business (``User``) make the staff app *and* its customer portal look
like their own brand:

* ``brand_color``   — one hex colour; the palette (dark, soft, ink, focus ring)
                      is derived from it so every component stays consistent.
* ``logo_filename`` — a PNG uploaded by the client, normalised to a square
                      512x512 transparent canvas and served from /branding.

Uploads are re-encoded with Pillow, so an HTML/SVG payload disguised as an image
can never be served back to a browser.
"""

import io
import os
import re

from PIL import Image

from flask import current_app, url_for

DEFAULT_COLOR = "#2563eb"
MAX_LOGO_BYTES = 2 * 1024 * 1024          # 2 MB upload ceiling
LOGO_PIXELS = 512
HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP", "GIF", "BMP"}

PRESETS = [
    ("#2563eb", "Blue"),
    ("#0f766e", "Teal"),
    ("#7c3aed", "Violet"),
    ("#c026d3", "Magenta"),
    ("#dc2626", "Red"),
    ("#ea580c", "Orange"),
    ("#ca8a04", "Gold"),
    ("#15803d", "Green"),
    ("#334155", "Slate"),
]


# ---------------------------------------------------------------------------
# Colour maths
# ---------------------------------------------------------------------------

def normalise_color(value):
    """'#2f6fed' / '2F6FED' -> '#2f6fed'; anything else -> ''."""
    match = HEX_RE.match((value or "").strip())
    return f"#{match.group(1).lower()}" if match else ""


def _rgb(color):
    color = normalise_color(color) or DEFAULT_COLOR
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def _hex(rgb):
    return "#" + "".join(f"{max(0, min(255, int(round(c)))):02x}" for c in rgb)


def _mix(a, b, weight):
    """Blend colour a towards b. weight 0 -> a, 1 -> b."""
    ar, ag, ab = a
    br, bg, bb = b
    return (ar + (br - ar) * weight, ag + (bg - ag) * weight,
            ab + (bb - ab) * weight)


BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
NIGHT = (10, 17, 32)


def palette(color):
    """Every token derived from one brand colour, for both themes."""
    base = _rgb(color)
    light = {
        "--brand": _hex(base),
        "--brand-dark": _hex(_mix(base, BLACK, 0.28)),
        "--brand-soft": _hex(_mix(base, WHITE, 0.86)),
        "--brand-ink": _hex(_mix(base, BLACK, 0.32)),
        "--focus": f"0 0 0 3px rgba({int(base[0])}, {int(base[1])}, "
                   f"{int(base[2])}, .35)",
        "--brand-line": _hex(_mix(base, WHITE, 0.55)),
    }
    lifted = _mix(base, WHITE, 0.32)
    dark = {
        "--brand": _hex(lifted),
        "--brand-dark": _hex(_mix(base, WHITE, 0.1)),
        "--brand-soft": _hex(_mix(base, NIGHT, 0.78)),
        "--brand-ink": _hex(_mix(base, WHITE, 0.72)),
        "--focus": f"0 0 0 3px rgba({int(lifted[0])}, {int(lifted[1])}, "
                   f"{int(lifted[2])}, .42)",
        "--brand-line": _hex(_mix(base, NIGHT, 0.55)),
    }
    return light, dark


def css(color):
    """A <style> payload overriding the brand tokens; '' means 'use defaults'."""
    color = normalise_color(color)
    if not color:
        return ""
    light, dark = palette(color)
    joined_light = "".join(f"{k}:{v};" for k, v in light.items())
    joined_dark = "".join(f"{k}:{v};" for k, v in dark.items())
    return (f':root,[data-theme="light"]{{{joined_light}}}'
            f'[data-theme="dark"]{{{joined_dark}}}'
            # the header picks up the brand as a slim accent line
            f'.topbar,.portalbar{{border-bottom:3px solid {light["--brand"]};}}')


# ---------------------------------------------------------------------------
# Logo storage
# ---------------------------------------------------------------------------

def logo_dir():
    path = os.path.join(current_app.instance_path, "branding")
    os.makedirs(path, exist_ok=True)
    return path


def logo_path(filename):
    if not filename:
        return None
    safe = os.path.basename(filename)
    candidate = os.path.join(logo_dir(), safe)
    return candidate if os.path.isfile(candidate) else None


def save_logo(user, storage):
    """Validate + normalise an upload. Returns (filename, error)."""
    raw = storage.read(MAX_LOGO_BYTES + 1)
    if not raw:
        return None, "The uploaded file was empty."
    if len(raw) > MAX_LOGO_BYTES:
        return None, "The logo must be 2 MB or smaller."
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except Exception:                       # noqa: BLE001 - any decode failure
        return None, "That file is not a readable image — please upload a PNG."

    if image.format not in ALLOWED_FORMATS:
        return None, "Unsupported image type — please upload a PNG."

    # normalise: square transparent canvas, no EXIF, no embedded scripts
    image = image.convert("RGBA")
    image.thumbnail((LOGO_PIXELS, LOGO_PIXELS), Image.LANCZOS)
    canvas = Image.new("RGBA", (LOGO_PIXELS, LOGO_PIXELS), (0, 0, 0, 0))
    canvas.paste(image, ((LOGO_PIXELS - image.width) // 2,
                         (LOGO_PIXELS - image.height) // 2), image)

    filename = f"logo-{user.id}.png"
    canvas.save(os.path.join(logo_dir(), filename), "PNG", optimize=True)
    return filename, ""


def delete_logo(user):
    path = logo_path(getattr(user, "logo_filename", ""))
    if path:
        try:
            os.remove(path)
        except OSError:
            pass
    user.logo_filename = ""
    return ""


def logo_url(user):
    """Cache-busted URL for the owner's logo, or '' when none is uploaded."""
    filename = getattr(user, "logo_filename", "") if user is not None else ""
    path = logo_path(filename)
    if not path:
        return ""
    version = int(os.path.getmtime(path))
    return url_for("brand_logo", uid=user.id, v=version)


# ---------------------------------------------------------------------------
# Template context
# ---------------------------------------------------------------------------

def for_user(user):
    """Everything the templates need about a business's branding."""
    color = normalise_color(getattr(user, "brand_color", "") if user else "")
    return {
        "color": color or DEFAULT_COLOR,
        "custom": bool(color),
        "css": css(color),
        "logo_url": logo_url(user),
        "name": (getattr(user, "business_name", "") or "EMI Assistant")
        if user else "EMI Assistant",
        "has_logo": bool(getattr(user, "logo_filename", "") if user else ""),
    }


def swatches():
    return PRESETS
