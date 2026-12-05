"""Length tokens shared by the offline grammar and independent requirement checks."""
import re

NUMBER = r"[0-9]+(?:\.[0-9]+)?"
DIAMETER = r"(?:直径|孔径|diameter|[ØøφΦ⌀])"
UNITS = {
    "mm": "mm", "毫米": "mm", "cm": "cm", "厘米": "cm", "m": "m", "米": "m",
    "inch": "inch", "inches": "inch", "英寸": "inch",
}
UNIT = "(?:" + "|".join(sorted(UNITS, key=len, reverse=True)) + ")"

PITCH_PAIR = re.compile(
    rf"孔(?:中心)?距\s*(?:改为|为|是|=|[:：])?\s*({NUMBER})\s*({UNIT})?"
    rf"\s*[x×*]\s*({NUMBER})\s*({UNIT})?(?![0-9.]|\s*[x×*])", re.I,
)
