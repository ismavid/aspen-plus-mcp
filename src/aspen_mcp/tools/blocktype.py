"""Block model type (RADFRAC, HEATER, ...) as opposed to the block's icon name.

On V15 a block node's Value is the ICON name the user picked (GEN-HS, ICON1,
FRACT1, TRIANGLE, VALVE3 ...), not the unit operation model. The model is the
node's HAP_RECORDTYPE attribute. Reading it falls back to the icon name when
the attribute is missing or does not look like a model name.
"""
from __future__ import annotations

import re
from typing import Any

HAP_RECORDTYPE = 6                      # HAPAttributeNumber (happ.tlb, V15)
_MODEL_NAME = re.compile(r"^[A-Z][A-Z0-9_-]{1,23}$")


def icon_name(blk: Any) -> str | None:
    try:
        v = blk.Value
    except Exception:
        return None
    text = "" if v is None else str(v).strip()
    return text or None


def model_type(blk: Any) -> str | None:
    """Unit operation model of a block node, or its icon name as a fallback."""
    try:
        rt = blk.AttributeValue(HAP_RECORDTYPE)
    except Exception:
        rt = None
    if isinstance(rt, str):
        rt = rt.strip().upper()
        if _MODEL_NAME.match(rt):
            return rt
    icon = icon_name(blk)
    return icon.upper() if icon else None


def type_fields(blk: Any) -> dict[str, str]:
    """{"type": model, "icon": icon} with the icon only when it differs."""
    model, icon = model_type(blk), icon_name(blk)
    out: dict[str, str] = {}
    if model:
        out["type"] = model
    if icon and icon.upper() != model:
        out["icon"] = icon
    return out
