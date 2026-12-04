"""读数解析与标准换算：把含单位字符串拆成可读的源单位与标准读数。

迁移规则：
- 温度读数统一到 °C（°F 按 (F-32)*5/9 换算）；
- 湿度读数统一到 %RH，光照强度统一到 lux，数值不变；
- 纯数字（无单位值）与无法解析的文本不猜测单位，留待核并给出办理原因。
"""
from __future__ import annotations

import re
from typing import Any

# 各读数字段的标准单位
FIELD_STANDARD_UNIT = {
    "温度读数": "°C",
    "湿度读数": "%RH",
    "光照强度": "lux",
}

_TEMP_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*°?\s*([CcFf℃℉])\s*$")
_HUMID_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(%RH|%|％)\s*$", re.IGNORECASE)
_LIGHT_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(lux|lx|勒克斯)\s*$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"^\s*-?\d+(?:\.\d+)?\s*$")

_FIELD_PATTERNS = {
    "温度读数": (_TEMP_RE, {"c": "°C", "℃": "°C", "f": "°F", "℉": "°F"}),
    "湿度读数": (_HUMID_RE, {"%rh": "%RH", "%": "%RH", "％": "%RH"}),
    "光照强度": (_LIGHT_RE, {"lux": "lux", "lx": "lux", "勒克斯": "lux"}),
}


def to_standard(value: float, unit: str) -> float:
    """把源单位数值换算为标准读数。温度统一到 °C，其余原样保留。"""
    if unit == "°F":
        return round((value - 32) * 5 / 9, 2)
    return round(value, 2)


def parse_reading(field: str, text: Any) -> dict[str, Any]:
    """解析含单位字符串。

    成功返回 {ok, original_text, source_value, source_unit, std_value, std_unit}；
    失败返回 {ok: False, reason}，reason 即待核办理原因。
    """
    raw = "" if text is None else str(text).strip()
    if not raw:
        return {"ok": False, "original_text": raw, "reason": "读数为空，无法核验"}
    pattern_unit = _FIELD_PATTERNS.get(field)
    if pattern_unit is None:
        return {"ok": False, "original_text": raw, "reason": f"字段{field}不属于可迁移读数"}
    pattern, unit_map = pattern_unit
    match = pattern.match(raw)
    if not match:
        if _NUMBER_RE.match(raw):
            return {
                "ok": False,
                "original_text": raw,
                "reason": "读数缺少单位，无法核验来源单位",
            }
        return {"ok": False, "original_text": raw, "reason": f"读数文本无法解析：{raw}"}
    value = float(match.group(1))
    unit = unit_map[match.group(2).casefold()]
    return {
        "ok": True,
        "original_text": raw,
        "source_value": value,
        "source_unit": unit,
        "std_value": to_standard(value, unit),
        "std_unit": FIELD_STANDARD_UNIT[field],
        "reason": "",
    }
