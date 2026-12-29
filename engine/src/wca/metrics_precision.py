"""Transparent, deterministic calibration helpers for local relationship metrics.

These are behavioural estimates from chat activity, not psychological measurements.
The pure helpers here are unit-tested and used by PeopleStore.get_person to:
  * discount obvious system/pat/red-packet/marketing/emoji-only/single-char noise;
  * cap the weight of very long copy-paste/link-like messages;
  * avoid false negatives from laughter/negated phrases;
  * shrink scores when the sample is too small and label confidence;
  * provide stable same-window deltas against the previous comparable point.
"""
from __future__ import annotations

import math
import re
from typing import Any, Mapping

METRICS_PRECISION_VERSION = "metrics-precision-v2"

# Public, deterministic window-local relationship index weights (3.3.3).
WINDOW_RELATION_WEIGHTS = {
    "effective_density": 0.28,
    "contact": 0.16,
    "continuity": 0.16,
    "reciprocity": 0.14,
    "emotion": 0.20,
    "affection": 0.06,
}
EFFECTIVE_DENSITY_K = 6.0          # effective interactions per week for ~63% density score
AFFECTION_DENSITY_K = 1.5          # petname hits per week for ~63% affection score
NEGATIVE_BITE = 0.60
NEGATIVE_FLOOR = 0.35


def effective_density(effective_count: float, window_days: int) -> tuple[float, float]:
    """Return (effective_interactions_per_week, saturated_0_100_score)."""
    weeks = max(1.0, float(max(1, window_days)) / 7.0)
    density = max(0.0, float(effective_count or 0.0)) / weeks
    score = 100.0 * (1.0 - math.exp(-density / EFFECTIVE_DENSITY_K))
    return round(density, 2), round(score, 1)


def affection_density_score(hits: float, window_days: int) -> float:
    weeks = max(1.0, float(max(1, window_days)) / 7.0)
    hpw = max(0.0, float(hits or 0.0)) / weeks
    return round(100.0 * (1.0 - math.exp(-hpw / AFFECTION_DENSITY_K)), 1)


def window_relation_index(*, effective_density_score: float, contact_index: float,
                          continuity_index: float, reciprocity_index: float,
                          emotion_index: float, negative_index: float,
                          affection_score: float,
                          weights: Mapping[str, float] | None = None) -> float:
    """Compose the window-local 0-100 relationship index (1 decimal)."""
    w = dict(WINDOW_RELATION_WEIGHTS)
    if isinstance(weights, Mapping):
        for k, v in weights.items():
            if k in w:
                try:
                    w[k] = float(v)
                except (TypeError, ValueError):
                    pass
    total_w = sum(w.values()) or 1.0
    def clamp(v: Any) -> float:
        try:
            return max(0.0, min(100.0, float(v or 0.0)))
        except (TypeError, ValueError):
            return 0.0
    base = (
        w["effective_density"] * clamp(effective_density_score)
        + w["contact"] * clamp(contact_index)
        + w["continuity"] * clamp(continuity_index)
        + w["reciprocity"] * clamp(reciprocity_index)
        + w["emotion"] * clamp(emotion_index)
        + w["affection"] * clamp(affection_score)
    ) / total_w
    neg_mult = max(NEGATIVE_FLOOR, 1.0 - NEGATIVE_BITE * clamp(negative_index) / 100.0)
    return round(max(0.0, min(100.0, base * neg_mult)), 1)

_NOISE_BASE_TYPES = {10000, 10002}
_PROMO_RE = re.compile(
    r"退订|回复R|拒收|领券|领取优惠|限时优惠|限时活动|立即领取|免费领|活动截止|"
    r"扫码领取|点击链接|识别二维码|参保|投保|续保|保费|保单|核保|理赔|月缴|年缴|"
    r"专属顾问|公众号|朋友圈广告|福利群发",
    re.I,
)
_SYSTEM_RE = re.compile(
    r"^(?:\[|【)?(?:系统消息|红包|微信红包|转账|收款|语音通话|视频通话|拍一拍|撤回)(?:\]|】)?|"
    r"撤回了一条消息|拍了拍|你有一笔.*转账|已收款|待收款|红包已被领取",
    re.I,
)
_URL_RE = re.compile(r"https?://|www\.", re.I)
_EMOJI_ONLY_RE = re.compile(
    r"^[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200d\s\.,!?~～，。！？、…·\-_/\\|:：;；()（）\[\]【】\"'“”‘’]+$"
)
_NEGATION_JOKE_RE = re.compile(r"不是[^，。！？,.!?\n]{0,8}|并非[^，。！？,.!?\n]{0,8}|(?:哈哈+|嘿嘿+|嘻嘻+|hhh+|233+)", re.I)


def _text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, bytes):
        try:
            content = content.decode("utf-8")
        except UnicodeDecodeError:
            content = content.decode("utf-8", "replace")
    return re.sub(r"\s+", " ", str(content)).strip()


def is_noise_message(content: Any, base_type: Any = 1, appmsg_type: Any = None) -> bool:
    """True for system/pat/red-packet/marketing/emoji-only/single-character spam."""
    try:
        bt = int(base_type or 0)
    except (TypeError, ValueError):
        bt = 0
    if bt in _NOISE_BASE_TYPES:
        return True
    raw = _text(content)
    if not raw:
        return True
    if raw.startswith("<sysmsg") or raw.startswith("<?xml") and "<sysmsg" in raw:
        return True
    if _SYSTEM_RE.search(raw[:120]):
        return True
    if _PROMO_RE.search(raw) and len(raw) >= 12:
        return True
    if _EMOJI_ONLY_RE.match(raw):
        return True
    compact = re.sub(r"\s+", "", raw)
    if 1 <= len(compact) <= 8 and len(set(compact)) == 1:
        return True
    return False


def message_weight(content: Any, base_type: Any = 1) -> float:
    """Relative contribution of one message: noise 0, long pasted text/link capped."""
    if is_noise_message(content, base_type):
        return 0.0
    raw = _text(content)
    n = len(raw)
    if n <= 1:
        return 0.35
    weight = 1.0
    if n > 120:
        weight = max(0.35, 120.0 / float(n))
    if _URL_RE.search(raw):
        weight = min(weight, 0.5)
    # One message should never dominate a relationship estimate.
    return round(weight, 3)


def clean_negative_text(content: Any) -> str:
    """Mask laughter/negated phrases so they do not count as negative sentiment."""
    raw = _text(content)
    return _NEGATION_JOKE_RE.sub(" ", raw)


def safe_ratio(numerator: Any, denominator: Any) -> float:
    try:
        n = float(numerator or 0)
        d = float(denominator or 0)
    except (TypeError, ValueError):
        return 0.0
    if d <= 0 or n <= 0:
        return 0.0
    return max(0.0, min(1.0, n / d))


def safe_delta(current: Any, previous: Any) -> float | None:
    try:
        if current is None or previous is None:
            return None
        return round(float(current) - float(previous), 1)
    except (TypeError, ValueError):
        return None


def confidence_info(total: int, active_days: int) -> tuple[str, str]:
    """Return (band, human note). Small samples are explicitly labelled."""
    if total <= 0:
        return "none", "还没有可统计的聊天"
    if total < 20 or active_days < 3:
        return "low", "样本少，仅供参考"
    if total < 80 or active_days < 7:
        return "medium", "样本量一般，可作参考"
    return "high", "聊天样本较充分"


def shrink_score(value: Any, baseline: float, total: int, active_days: int) -> float:
    """Shrink a 0-100 score toward a neutral baseline when the sample is small."""
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        v = 0.0
    v = max(0.0, min(100.0, v))
    if total <= 0:
        return 0.0
    if total >= 20 and active_days >= 3:
        return round(v, 1)
    # Effective sample with a stability penalty for bursty/too-recent activity.
    eff = max(0.0, float(total))
    if active_days < 3:
        eff *= max(0.25, active_days / 3.0)
    strength = eff / (eff + 20.0)
    out = baseline + (v - baseline) * strength
    # Keep the tiny single-message cap (<=25) but do not hard-cap other
    # small samples at identical plateaus: continuous shrinkage preserves
    # relative differences between 2..19-message windows.
    if total <= 1:
        out = min(out, 25.0)
    return round(max(0.0, min(100.0, out)), 1)


def calibrate_metrics(metrics: Mapping[str, Any], *, total: int, active_days: int,
                      noise_ratio: float = 0.0, burst_ratio: float = 0.0) -> dict[str, Any]:
    """Calibrate displayed indices and attach sample/confidence metadata."""
    noise = max(0.0, min(0.8, float(noise_ratio or 0.0)))
    burst = max(0.0, min(0.8, float(burst_ratio or 0.0)))
    effective = max(0.0, float(total) * (1.0 - noise) * (1.0 - 0.35 * burst))
    # Effective sample is used for confidence/shrinkage, never to invent data.
    eff_int = int(round(effective))
    band, note = confidence_info(eff_int, active_days)
    out: dict[str, Any] = {}
    specs = {
        "relation_index": 45.0,
        "interaction_index": 45.0,
        "emotion_index": 50.0,
        "negative_index": 0.0,
    }
    for key, baseline in specs.items():
        raw = metrics.get(key)
        if raw is None:
            out[key] = None
            continue
        try:
            val = max(0.0, min(100.0, float(raw)))
        except (TypeError, ValueError):
            val = baseline
        # Noise/burst slightly discount non-neutral indices without changing signs.
        discounted = baseline + (val - baseline) * (1.0 - min(0.35, noise * 0.5 + burst * 0.2))
        if eff_int >= 20 and active_days >= 3:
            final = round(max(0.0, min(100.0, discounted)), 1)
        else:
            final = shrink_score(discounted, baseline, eff_int, active_days)
        out[key] = final
    out["confidence"] = band
    out["note"] = note
    out["sample_size"] = int(total)
    out["effective_sample_size"] = eff_int
    out["active_days"] = int(active_days)
    out["noise_ratio"] = round(noise, 3)
    out["burst_ratio"] = round(burst, 3)
    out["calibrated"] = bool(eff_int < 20 or active_days < 3 or noise > 0 or burst > 0)
    out["version"] = METRICS_PRECISION_VERSION
    return out
