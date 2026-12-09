"""Quadrilateral 4-corner calibration and 3x3 AprilTag bilinear interpolation.

Maps a calibrated quadrilateral defined by four pan/tilt corner angles
(tl, tr, bl, br) onto a 3x3 row-major grid of 9 AprilTag positions:

    1  2  3
    4  5  6
    7  8  9
"""

from __future__ import annotations

import math
import re

QUAD_CORNER_KEYS = (
    "quad_tl_pan",
    "quad_tl_tilt",
    "quad_tr_pan",
    "quad_tr_tilt",
    "quad_bl_pan",
    "quad_bl_tilt",
    "quad_br_pan",
    "quad_br_tilt",
)
QUAD_CONFIGURED_KEY = "quad_configured"
QUAD_TAG_IDS_KEY = "quad_tag_ids"
DEFAULT_QUAD_TAG_IDS = (1, 2, 3, 4, 5, 6, 7, 8, 9)
APRILTAG_MAX_ID = 586
_CORNER_NAMES = ("tl", "tr", "bl", "br")


def parse_tag_id_grid(raw_value):
    """Parse 9 unique AprilTag IDs (0..586) from a comma/space-separated string or sequence."""
    if raw_value is None:
        return DEFAULT_QUAD_TAG_IDS
    if isinstance(raw_value, (list, tuple)):
        tokens = [str(item).strip() for item in raw_value if str(item).strip() != ""]
    else:
        text = str(raw_value).strip()
        if not text:
            return DEFAULT_QUAD_TAG_IDS
        tokens = [token for token in re.split(r"[\s,，;；]+", text) if token]

    if len(tokens) != 9:
        raise ValueError("9 格 AprilTag ID 必须正好包含 9 个整数")

    parsed = []
    seen = set()
    for token in tokens:
        if not re.fullmatch(r"-?\d+", token):
            raise ValueError(f"AprilTag ID 无效：{token}")
        tag_id = int(token)
        if tag_id < 0 or tag_id > APRILTAG_MAX_ID:
            raise ValueError(f"AprilTag ID 必须在 0 到 {APRILTAG_MAX_ID} 之间")
        if tag_id in seen:
            raise ValueError(f"9 格 AprilTag ID 不能重复：{tag_id}")
        seen.add(tag_id)
        parsed.append(tag_id)
    return tuple(parsed)


def validate_corners(corners):
    """Validate and normalize a mapping with keys 'tl', 'tr', 'bl', 'br' -> (pan, tilt)."""
    if not isinstance(corners, dict):
        raise ValueError("角点坐标必须是字典")
    normalized = {}
    for corner in _CORNER_NAMES:
        if corner not in corners:
            raise ValueError(f"缺少角点坐标：{corner}")
        pair = corners[corner]
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"角点 {corner} 必须包含水平和俯仰两个角度")
        try:
            pan = float(pair[0])
            tilt = float(pair[1])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"角点 {corner} 角度必须是数字") from exc
        if not (math.isfinite(pan) and math.isfinite(tilt)):
            raise ValueError(f"角点 {corner} 角度必须是有限数值")
        if not (-180.0 <= pan <= 180.0 and -180.0 <= tilt <= 180.0):
            raise ValueError(f"角点 {corner} 角度必须在 -180 到 180 度之间")
        normalized[corner] = (pan, tilt)
    return normalized


def interpolate_quad_grid(corners, tag_ids=DEFAULT_QUAD_TAG_IDS):
    """Bilinearly interpolate 9 tag positions in 3x3 row-major order (1 2 3 / 4 5 6 / 7 8 9)."""
    norm_corners = validate_corners(corners)
    norm_tags = parse_tag_id_grid(tag_ids)
    tl = norm_corners["tl"]
    tr = norm_corners["tr"]
    bl = norm_corners["bl"]
    br = norm_corners["br"]

    grid = []
    for idx in range(9):
        row = idx // 3
        col = idx % 3
        u = col / 2.0
        v = row / 2.0
        w_tl = (1.0 - u) * (1.0 - v)
        w_tr = u * (1.0 - v)
        w_bl = (1.0 - u) * v
        w_br = u * v
        pan = w_tl * tl[0] + w_tr * tr[0] + w_bl * bl[0] + w_br * br[0]
        tilt = w_tl * tl[1] + w_tr * tr[1] + w_bl * bl[1] + w_br * br[1]
        grid.append(
            {
                "slot": idx + 1,
                "row": row,
                "col": col,
                "tag_id": int(norm_tags[idx]),
                "pan": round(pan, 3),
                "tilt": round(tilt, 3),
                "u": u,
                "v": v,
            }
        )
    return grid


def resolve_tag_angles(tag_id, corners, tag_ids=DEFAULT_QUAD_TAG_IDS):
    """Return (pan, tilt) for tag_id in the interpolated grid, or None if not mapped."""
    try:
        target_id = int(tag_id)
    except (TypeError, ValueError):
        return None
    for cell in interpolate_quad_grid(corners, tag_ids=tag_ids):
        if cell["tag_id"] == target_id:
            return (cell["pan"], cell["tilt"])
    return None


def _float_setting(setting_getter, key, default=0.0):
    raw = setting_getter(key, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = float(default)
    if not math.isfinite(value):
        value = float(default)
    return min(max(value, -180.0), 180.0)


def load_quad_config(setting_getter):
    """Load corners, configured flag, tag_ids, and computed 3x3 grid from settings."""
    corners = {
        "tl": (
            _float_setting(setting_getter, "quad_tl_pan", 0.0),
            _float_setting(setting_getter, "quad_tl_tilt", 0.0),
        ),
        "tr": (
            _float_setting(setting_getter, "quad_tr_pan", 0.0),
            _float_setting(setting_getter, "quad_tr_tilt", 0.0),
        ),
        "bl": (
            _float_setting(setting_getter, "quad_bl_pan", 0.0),
            _float_setting(setting_getter, "quad_bl_tilt", 0.0),
        ),
        "br": (
            _float_setting(setting_getter, "quad_br_pan", 0.0),
            _float_setting(setting_getter, "quad_br_tilt", 0.0),
        ),
    }
    raw_configured = str(setting_getter(QUAD_CONFIGURED_KEY, "") or "").strip().lower()
    configured = raw_configured in {"1", "true", "yes", "on"}
    raw_tags = setting_getter(QUAD_TAG_IDS_KEY, "")
    try:
        tag_ids = parse_tag_id_grid(raw_tags)
    except ValueError:
        tag_ids = DEFAULT_QUAD_TAG_IDS
    return {
        "corners": corners,
        "configured": configured,
        "tag_ids": tag_ids,
        "grid": interpolate_quad_grid(corners, tag_ids=tag_ids),
    }
