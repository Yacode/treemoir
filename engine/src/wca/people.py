"""Persistent people library database for Treemoir.

The local index (assets.db) is a read-only synced store.  Curated profiles,
aliases, group memberships and relationship notes live in a separate writable
SQLite database under ``<app-home>/people/people.sqlite``.

An optional seed may be stored in ``people_seed.json`` (this repository ships
an empty seed).  Live metrics (single-chat totals, shared groups) can be
refreshed from assets.db.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from datetime import date, timedelta
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .dimensions import ensure_dimension_schema, scan_private_dimensions, ensure_dimension_snapshots, get_dimension_profile, ensure_love_profile
from . import metrics_precision
MAX_FIELD_SECTIONS = 40
MAX_FIELD_LINES = 60
MAX_FIELD_CHARS = 4000
MAX_NOTE_CHARS = 20000
CATEGORY_LABELS = {
    "self": "本人", "partner": "伴侣", "family": "家人", "daughter": "子女",
    "friend": "朋友 / 死党", "work": "职场", "old": "旧部", "client": "客户",
    "service": "服务", "other": "未分类",
}
RELATION_FILTER_GROUPS = {
    "family": {"family", "daughter"}, "partner": {"partner"}, "friend": {"friend"},
    "colleague": {"work", "old"}, "client": {"client"}, "service": {"service"},
    "other": {"other"},
}
RELATION_KINDS = {
    "partner": "伴侣", "family": "家人", "parent": "父母 / 子女", "friend": "朋友",
    "work": "职场", "old": "旧部", "special": "特殊标注", "other": "其他",
}
TIERS = ("A", "B", "C", "D", "")

# Persistent affiliation / colour groups.  Every person belongs either to a
# work unit (distinct shades of blue) or a life circle (distinct shades of red).
AFFILIATIONS: dict[str, dict[str, str]] = {
    "work:company": {"label": "工作单位", "domain": "work", "color": "#1f4f9c"},
    "work:partner": {"label": "合作方", "domain": "work", "color": "#2f78d8"},
    "work:other": {"label": "其他工作单位", "domain": "work", "color": "#7a9cc9"},
    "life:family": {"label": "核心家人 / 伴侣", "domain": "life", "color": "#c6283d"},
    "life:relatives": {"label": "大家庭 / 亲友圈", "domain": "life", "color": "#b83a4b"},
    "life:friends_misc": {"label": "其他朋友", "domain": "life", "color": "#df6470"},
    "life:community": {"label": "邻里 / 车友", "domain": "life", "color": "#b5475a"},
    "life:services": {"label": "生活服务 / 老师", "domain": "life", "color": "#e07a82"},
    "life:other": {"label": "其他生活联系", "domain": "life", "color": "#cf7d87"},
    "self": {"label": "我", "domain": "self", "color": "#1f7a4d"},
}
DOMAIN_COLORS = {"life": "#d1495b", "work": "#2f6fd0", "mixed": "#8a4fc7", "self": "#1f7a4d"}

_LIFE_GROUP_RE = re.compile(
    r"家|亲人|爸爸|妈妈|爷爷|奶奶|宝宝|女儿|娘家|相亲|幸福|吃鸡|开黑|lol|老友|死党|"
    r"高中|高三|同学|自驾|旅行|聚会|粉丝|车友|乘客|邻居|小区|业主|宠物|"
    r"婚礼|生日|周末|兄弟|姐妹|精彩人生",
    re.I,
)
_WORK_GROUP_RE = re.compile(
    r"工作|内部|项目|运营|推广|客户|对接|事业部|公司|集团|科技|教育|网络|文化|传媒|服务|审核|公众号|短信|外呼|"
    r"投放|直播|内容|设计|海报|拍摄|面试|招聘|会议|培训|业务|销售|渠道|合作|平台|店铺|订单|售后|发货|客服|宣传|"
    r"采购|物料|发布会|财务|crm|sem|ka|信息流|朋友圈|抖音|头条|百度|巨量|电梯|led|媒体|融媒体|策略|咨询|报价|资料|"
    r"系统|技术|运维|上线|测试|互娱|商会|小红书|口播|演出|演员|获客|千川|广点通|快手|视频号|企微|彩信|语音|智能|"
    r"健康|医疗|保障|保险|小组|团队|社群|短视频|"
    r"剪辑|摄影|宣传片|策划|合同|协议|投标|开始了|起量|拍摄",
    re.I,
)
_KNOWN_GROUP_DOMAIN: dict[str, str] = {}

_RECENT_WORK_RE = re.compile(
    r"项目|单子|利润|B端|获客|客户|合同|报价|投放|运营|推广|招聘|工资|提成|供应链|直播|电商|工厂|样品|大货|"
    r"代运营|资金|财务|物流|回款|发票|付款|收款|渠道|对接|合作|业务|公司|创业|注册|股份|分成|素材|拍摄|剪辑|"
    r"设计|开发|系统|小程序|商城|平台|流量|转化|复购|销售|门店|品牌|营销|采购|供应商|订单|发货|售后|客服|"
    r"面试|入职|离职|社保|成本|预算|方案|签约|代理|加盟|培训|课程|学费|招生|学历|高考|志愿|网校|保险|"
    r"公众号|朋友圈|广告|千川|巨量|百度|头条|抖音|快手|视频号|智能|短信|外呼|淘宝|拼多多|天猫|京东",
    re.I,
)
_RECENT_LIFE_RE = re.compile(
    r"家人|爸妈|爸爸|妈妈|老婆|老公|媳妇|孩子|女儿|儿子|吃饭|喝酒|喝茶|身体|医院|看病|体检|旅游|自驾|"
    r"搬家|装修|生日|结婚|婚礼|聚会|朋友|周末|心情|睡觉|衣服|礼物|学校|幼儿园|考试|钢琴|电影|演唱会|唱歌|"
    r"游戏|吃鸡|开黑|兄弟|姐妹|阿姨|叔叔|爷爷|奶奶|外婆|外公|回家|过年|春节|中秋|端午|五一|十一|放假|度假|"
    r"火锅|烧烤|咖啡|奶茶|水果|买菜|做饭|散步|健身|跑步|钓鱼|宠物|天气|感冒|发烧|咳嗽|护肤|美容|按摩|养生|"
    r"泡脚|茶叶|洗车|保养|年检|违章|停车|地铁|公交|机票|火车|酒店|民宿|景点|拍照|红包|转账",
    re.I,
)
_OTHER_AFFILIATIONS = {"life:services", "life:community", "life:other", "work:other"}

_EMO_POS_RE = re.compile(
    r"开心|高兴|快乐|幸福|喜欢|爱你|想你|想念|么么|亲亲|宝贝|抱抱|辛苦|谢谢|感谢|感恩|太好了|真棒|厉害|加油|晚安|早安|"
    r"生日快乐|节日快乐|新年快乐|注意身体|保重|照顾好自己|心疼|温暖|治愈|舒服|放松|好玩|有意思|笑死|哈哈|嘿嘿|嘻嘻|期待|"
    r"见面|陪你|等你|顺利|平安|健康|好梦|别担心|别难过|不要难过|有我在|我陪你|摸摸头|不哭|乖|辛苦啦|辛苦了|"
    r"🌹|❤|😘|🥰|😍|🤗|😂|😊|😄|😁|🥳|🙏|👍|💕|💗|💖"
)
_EMO_NEGATED_POS_RE = re.compile(r"不(?:太)?(?:开心|高兴|快乐|喜欢|舒服|顺利|满意|幸福)|没(?:意思|开心|感觉)")
_EMO_COMFORT_RE = re.compile(
    r"(?:别|不要|不用|不必)(?:担心|难过|伤心|生气|自责|害怕|焦虑|紧张)|没事的?|不要紧|别怕|不辛苦|不累|不烦"
)
_EMO_LIFE_RE = re.compile(
    r"家人|爸妈|爸爸|妈妈|老婆|老公|孩子|女儿|儿子|爷爷|奶奶|外婆|外公|吃饭|做饭|美食|好吃|火锅|烧烤|咖啡|奶茶|水果|买菜|"
    r"周末|放假|假期|旅游|旅行|自驾|搬家|装修|电影|演唱会|音乐|游戏|吃鸡|开黑|健身|跑步|散步|宠物|购物|衣服|礼物|生日|"
    r"结婚|婚礼|聚会|朋友|兄弟|姐妹|睡觉|起床|身体|医院|体检|看病|感冒|发烧|天气|下雨|下雪|风景|照片|拍照|按摩|泡脚|喝茶|"
    r"喝酒|干杯|团圆|过年|春节|中秋|端午|五一|十一|怀孕|宝宝|幼儿园|学校|老师"
)
_EMO_DEEP_RE = re.compile(
    r"其实|说实话|心里话|真心话|内心|心里|心情|感受|情绪|梦想|理想|人生|活着|意义|回忆|小时候|以前|过去|想起|怀念|"
    r"舍不得|放不下|在乎|感情|坦白|秘密|信任|依赖|安全感|未来|打算|计划"
)
# Negative venting / complaints / low mood (soft negative, medium-high penalty)
_EMO_NEG_SOFT_RE = re.compile(
    r"难过|伤心|委屈|压力|焦虑|抑郁|害怕|孤独|寂寞|迷茫|困惑|难受|崩溃|撑不住|扛不住|顶不住|受不了|脆弱|担心|担忧|想哭|心累|疲惫|疲乏|"
    r"低落|压抑|痛苦|失落|无助|失眠|不开心|不高兴|不舒服|没意思|不喜欢|心烦|好烦|很烦|太烦|烦躁|烦死|埋怨|抱怨|吐槽|糟心|"
    r"好累|太累|很累|累了|累死|累坏|郁闷|自责|内疚|后悔|自卑|不被理解|没人懂|想逃|逃避|没劲|提不起|摆烂|emo|很丧|好丧|"
    r"不想说话|不想理人|叹气|唉|心酸|心寒|绝望|恐惧|紧张|不安|烦躁不安|快疯了|疯了|气哭|哭了|眼泪|委屈巴巴|难受死"
)
# Conflict / accusation / hostility (heavy negative)
_EMO_NEG_CONFLICT_RE = re.compile(
    r"生气|愤怒|吵架|争吵|吵了|滚开|滚蛋|你滚|滚远点|滚出去|闭嘴|讨厌|烦人|无语|失望|冷漠|冷战|冷暴力|分手|离婚|拉黑|删了|删除|绝交|别联系|"
    r"不理我|别理我|不想理|不理你|你骗|骗我|骗子|撒谎|背叛|出轨|恶心|受够|恨你|活该|报应|随便你|随你便|爱怎样怎样|別烦|别烦|别问|"
    r"指责|怪我|都怪你|都是你|你总是|你从来|你每次都|凭什么|烦不烦|够了|受够了|忍够了|我忍|胡说|瞎说|放屁|扯淡|呵呵|行了吧|"
    r"算了算了|当我没说|敷衍|威胁|恐吓|逼我|你敢|有病|神经病|傻逼|废物|差劲|你真没用|没用的东西|笨死|蠢货|脑子有病|不靠谱|你变了|"
    r"不想过|过不下去|分开吧|到此为止|别再联系|别再找我|求你了放过|别来烦|少来|别装|虚伪|恶心死了|气死|气死了"
)
_EMO_GROW_RE = re.compile(
    r"成长|学习|读书|课程|复盘|进步|目标|习惯|自律|提升|启发|思考|认知|观点|看法|觉得|认为|想法|讨论|建议|理解|判断|"
    r"价值观|哲学|意义|规划|心得|反思|进步|灵感"
)
_EMO_PROMO_RE = re.compile(
    r"参保|投保|续保|保费|保额|理赔|报销|医疗险|重疾险|保障|免赔|保单|核保|拒保|既往症|结节|高血压|糖尿病|"
    r"扫码|识别二维码|长按|点击链接|点击|立即|倒计时|截止|限时|优惠|折扣|福利|领取|免费领|回复R|拒收|退订|客服|专属顾问|"
    r"通知|温馨提醒|重要提醒|最后提醒|活动|补贴|赠险|特药|赔付|报销比例|月缴|年缴|价格|保费|百万医疗|普惠|公众号|朋友圈|"
    r"@所有人|https?://|www\.|http", re.I)
_EMO_WORK_RE = re.compile(
    _RECENT_WORK_RE.pattern +
    r"|会议|开会|汇报|周报|日报|加班|KPI|PPT|文案|海报|口播|采访稿|采访|推文|稿件|脚本|排版|封面|标题|选题|排期|审核|过稿|定稿|"
    r"物料|样品|链接|网址|后台|登录|账号|密码|权限|技术|测试|上线|发布|推送|投放|计划|转化|业绩|开单|首咨|首单|线索|资源|名单|"
    r"电话|号码|学员|报名|理赔|参保|投保|续保|核保|保单|二维码|扫码|系统|数据|报表|表格|发票|付款|收款|结算|佣金|提成|工资|"
    r"项目|客户|合同|报价|方案|内容|视频|直播|运营|推广|渠道|素材|拍摄|剪辑|设计|开发|商城|平台|流量|销售|门店|品牌|营销|采购|订单",
    re.I)


DEFAULT_SCORING_CONFIG = {
    "emotion_weights": {"positive": 8.0, "deep": 10.0, "soft_neg": -2.5, "conflict_neg": -9.0, "work": -2.0},
    "emotion": {"shrink_k": 30.0, "side_min": 0.25, "side_max": 2.60, "e_min": 0.20, "e_max": 2.00},
    "negative": {"soft_weight": 1.0, "conflict_weight": 2.0, "shrink_k": 30.0, "slope": 0.40, "floor": 0.35},
    "relation": {"interaction_weight": 0.6, "emotion_weight": 0.4},
    "reciprocity": {"private_base": 0.7, "private_slope": 0.3, "group_base": 0.7, "group_slope": 0.3},
    "group": {"activity_weight": 1.0, "size_gamma": 1.8, "dialog_window_sec": 600},
    "recency": {"half_life_days": 365.0},
    "interaction": {"index_max_c": 300000.0},
    "tiers": {"general": 20, "friendly": 35, "close": 48, "intimate": 58},
    "radius": {"full_score": 65.0},
    "continuity": {"months_k": 6.0},
    "dimensions": {"friend_gate": 60.0},
}
SCORING_CONFIG_BOUNDS = {
    "emotion_weights.positive": (-20, 20), "emotion_weights.deep": (-20, 20),
    "emotion_weights.soft_neg": (-30, 20), "emotion_weights.conflict_neg": (-50, 10),
    "emotion_weights.work": (-20, 10),
    "emotion.shrink_k": (0, 500), "emotion.side_min": (0.05, 1.0), "emotion.side_max": (1.01, 5.0),
    "emotion.e_min": (0.01, 1.0), "emotion.e_max": (1.01, 6.0),
    "negative.soft_weight": (0, 10), "negative.conflict_weight": (0, 12),
    "negative.shrink_k": (0, 500), "negative.slope": (0, 1.0), "negative.floor": (0.05, 1.0),
    "relation.interaction_weight": (0, 1), "relation.emotion_weight": (0, 1),
    "reciprocity.private_base": (0, 1), "reciprocity.private_slope": (0, 1),
    "reciprocity.group_base": (0, 1), "reciprocity.group_slope": (0, 1),
    "group.activity_weight": (0, 2), "group.size_gamma": (0.1, 4.0), "group.dialog_window_sec": (60, 86400),
    "recency.half_life_days": (1, 36500), "interaction.index_max_c": (100, 1e9),
    "tiers.general": (0, 100), "tiers.friendly": (0, 100), "tiers.close": (0, 100), "tiers.intimate": (0, 100),
    "radius.full_score": (1, 100),
    "continuity.months_k": (0, 120),
    "dimensions.friend_gate": (0, 100),
}


def _scfg(cfg: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    # Plain dict check: typing.Mapping isinstance was ~0.3 s across 96k calls.
    return cfg if isinstance(cfg, dict) and "emotion_weights" in cfg else DEFAULT_SCORING_CONFIG


def merge_scoring_config(base: Mapping[str, Any] | None = None, updates: Mapping[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in DEFAULT_SCORING_CONFIG.items():
        out[k] = dict(v) if isinstance(v, dict) else v
    def apply(src: Mapping[str, Any] | None) -> None:
        if not isinstance(src, Mapping):
            return
        for k, v in src.items():
            if k not in out:
                continue
            if isinstance(out[k], dict):
                if isinstance(v, Mapping):
                    for kk, vv in v.items():
                        if kk in out[k]:
                            try:
                                out[k][kk] = float(vv) if isinstance(out[k][kk], float) else int(round(float(vv)))
                            except (TypeError, ValueError):
                                pass
            else:
                try:
                    out[k] = float(v) if isinstance(out[k], float) else int(round(float(v)))
                except (TypeError, ValueError):
                    pass
    apply(base)
    apply(updates)
    for key, (lo, hi) in SCORING_CONFIG_BOUNDS.items():
        a, b = key.split(".", 1)
        if a in out and b in out[a]:
            out[a][b] = max(lo, min(hi, out[a][b]))
    e = out["emotion"]
    if e["side_max"] <= e["side_min"] + 0.05: e["side_max"] = e["side_min"] + 0.05
    if e["e_max"] <= e["e_min"] + 0.05: e["e_max"] = e["e_min"] + 0.05
    r = out["relation"]
    if r["interaction_weight"] + r["emotion_weight"] <= 0:
        r["interaction_weight"], r["emotion_weight"] = 0.6, 0.4
    t = out["tiers"]
    for a, b in (("general", "friendly"), ("friendly", "close"), ("close", "intimate")):
        if t[b] < t[a]: t[b] = t[a]
    return out


def _negative_index(neg_soft: int, neg_conflict: int, total: int, cfg: Mapping[str, Any] | None = None) -> int:
    """0-100 negative intensity with small-sample shrinkage; conflict weighted 2x soft."""
    cfg = _scfg(cfg)
    nc = cfg["negative"]
    total = int(total or 0)
    if total <= 0:
        return 0
    weighted = (float(nc["soft_weight"]) * float(neg_soft or 0) + float(nc["conflict_weight"]) * float(neg_conflict or 0)) / (total + float(nc["shrink_k"]))
    return max(0, min(100, int(round(100.0 * (1.0 - math.exp(-weighted * 4.0))))))


def _side_emotion(total: int, positive: int, life: int, deep: int, work: int,
                  neg_soft: int = 0, neg_conflict: int = 0,
                  cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    cfg = _scfg(cfg)
    ew = cfg["emotion_weights"]; ec = cfg["emotion"]
    total = int(total or 0)
    if total <= 0:
        return {"factor": 1.0, "label": "无发言", "positive_ratio": 0.0, "life_ratio": 0.0,
                "deep_ratio": 0.0, "work_ratio": 0.0, "neg_soft_ratio": 0.0,
                "neg_conflict_ratio": 0.0, "negative_index": 0}
    pos = float(positive or 0) / total
    lif = float(life or 0) / total
    dep = float(deep or 0) / total
    wrk = float(work or 0) / total
    soft = float(neg_soft or 0) / total
    conf = float(neg_conflict or 0) / total
    raw = (1.0 + float(ew["positive"]) * pos + float(ew["deep"]) * dep
           + float(ew["soft_neg"]) * soft + float(ew["conflict_neg"]) * conf
           + float(ew["work"]) * wrk)
    shrink = total / (total + float(ec["shrink_k"])) if float(ec["shrink_k"]) > 0 else 1.0
    factor = round(max(float(ec["side_min"]), min(float(ec["side_max"]), 1.0 + (raw - 1.0) * shrink)), 4)
    if factor >= 1.50:
        label = "高暖"
    elif factor >= 1.28:
        label = "偏暖"
    elif factor >= 1.08:
        label = "温和"
    elif factor >= 0.85:
        label = "平和"
    elif conf >= 0.05:
        label = "冲突偏多"
    elif factor >= 0.65:
        label = "偏务实"
    else:
        label = "偏冷/冲突"
    return {"factor": factor, "label": label, "positive_ratio": round(pos, 4),
            "life_ratio": round(lif, 4), "deep_ratio": round(dep, 4), "work_ratio": round(wrk, 4),
            "neg_soft_ratio": round(soft, 4), "neg_conflict_ratio": round(conf, 4),
            "negative_index": _negative_index(neg_soft, neg_conflict, total, cfg)}


def _closeness_index(c: float, cfg: Mapping[str, Any] | None = None) -> int:
    if not c or c <= 0:
        return 0
    cfg = _scfg(cfg)
    val = 100.0 * math.log1p(float(c)) / math.log1p(float(cfg["interaction"]["index_max_c"]))
    return max(0, min(100, int(round(val))))


def _relation_index_from_parts(interaction_index: int, emotion_index: int, recency_factor: float,
                               negative_index: float = 0.0, cfg: Mapping[str, Any] | None = None) -> int:
    """Composite 0-100 relationship index with warmth and negative-emotion bite."""
    cfg = _scfg(cfg)
    rel = cfg["relation"]; nc = cfg["negative"]
    inter = max(0, min(100, int(interaction_index or 0)))
    emo = max(0, min(100, int(emotion_index if emotion_index is not None else 50)))
    neg = max(0.0, min(100.0, float(negative_index or 0.0)))
    if inter <= 0 and emo <= 50 and neg <= 0:
        return 0
    temperature = 2 * emo - 100
    base = max(0.0, min(100.0, float(rel["interaction_weight"]) * inter + float(rel["emotion_weight"]) * temperature))
    neg_mult = max(float(nc["floor"]), 1.0 - float(nc["slope"]) * (neg / 100.0))
    r = max(0.0, min(1.0, float(recency_factor if recency_factor is not None else 0.0)))
    return max(0, min(100, int(round(base * r * neg_mult))))


def _parse_day(d: str) -> date:
    return date.fromisoformat(str(d)[:10])


def _day_span_days(start_day: str, end_day: str) -> int:
    return max(1, (_parse_day(end_day) - _parse_day(start_day)).days + 1)


def _month_last_day(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    if m == 12:
        nxt = date(y + 1, 1, 1)
    else:
        nxt = date(y, m + 1, 1)
    return (nxt - timedelta(days=1)).isoformat()


def _shift_ym(ym: str, delta_months: int) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    idx = y * 12 + (m - 1) + int(delta_months)
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _longest_gap_days(active_days: Iterable[str], start_day: str, end_day: str) -> int:
    sd = _parse_day(start_day).toordinal()
    ed = _parse_day(end_day).toordinal()
    ords = sorted({_parse_day(d).toordinal() for d in active_days if start_day <= str(d)[:10] <= end_day})
    if not ords:
        return max(1, ed - sd + 1)
    gaps = [ords[0] - sd]
    gaps.extend(max(0, b - a - 1) for a, b in zip(ords, ords[1:]))
    gaps.append(ed - ords[-1])
    return max(1, max(gaps))


def _compose_window_profile(*, private_total: float, private_me: float,
                            g_me: float, g_them: float, emo_counts: Mapping[str, Any] | None,
                            affection_hits: float, active_days: Iterable[str],
                            start_day: str, end_day: str, as_of_ts: int,
                            last_contact_ts: int = 0, cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Compose window-local metrics from window aggregates (pure, deterministic)."""
    cfg = _scfg(cfg)
    window_days = _day_span_days(start_day, end_day)
    p_tot = max(0.0, float(private_total or 0.0))
    p_me = max(0.0, float(private_me or 0.0))
    p_other = max(0.0, p_tot - p_me)
    g_me = max(0.0, float(g_me or 0.0))
    g_them = max(0.0, float(g_them or 0.0))
    g_sum = g_me + g_them
    rcfg = cfg["reciprocity"]
    if p_tot > 0:
        p_recip = 2.0 * min(p_me, p_other) / p_tot
    else:
        p_recip = 0.0
    g_recip = (2.0 * min(g_me, g_them) / g_sum) if g_sum > 0 else 0.0
    p_eff = p_tot * (float(rcfg["private_base"]) + float(rcfg["private_slope"]) * p_recip) if p_tot > 0 else 0.0
    g_eff = g_sum * (float(rcfg["group_base"]) + float(rcfg["group_slope"]) * g_recip) if g_sum > 0 else 0.0
    effective_count = p_eff + g_eff
    density, density_score = metrics_precision.effective_density(effective_count, window_days)
    days = sorted({str(d)[:10] for d in (active_days or []) if str(d)[:10] and start_day <= str(d)[:10] <= end_day})
    active_count = len(days)
    if p_tot > 0 and active_count == 0:
        # Monthly-only fixtures without daily buckets: deterministic fallback estimate.
        active_count = min(window_days, max(1, int(round(math.sqrt(p_tot)))))
    contact = max(0.0, min(100.0, 100.0 * active_count / window_days))
    longest_gap = _longest_gap_days(days, start_day, end_day) if days else window_days
    continuity = max(0.0, min(100.0, contact * (1.0 - 0.5 * min(1.0, longest_gap / float(window_days)))))
    emo = _emotion_metrics(emo_counts or {}, cfg)
    emotion_index = float(emo["emotion_index"])
    negative_index = float(emo["negative_index"])
    neg_effect = max(int(emo["negative_index"]), int(emo["negative_self_index"]), int(emo["negative_other_index"]))
    aff_hits = max(0.0, float(affection_hits or 0.0))
    affection_score = metrics_precision.affection_density_score(aff_hits, window_days)
    reciprocity = p_recip if p_tot > 0 else g_recip
    has_data = bool(p_tot > 0 or g_sum > 0 or int((emo_counts or {}).get("total") or 0) > 0 or active_count > 0)
    # Inactive/冷淡天数 is window-local: no contact in window == full window span.
    start_ts = int(time.mktime(time.strptime(start_day, "%Y-%m-%d")))
    if last_contact_ts and last_contact_ts >= start_ts and last_contact_ts <= as_of_ts:
        inactive_days = int(min(window_days, max(0, (as_of_ts - last_contact_ts) // 86400)))
    else:
        inactive_days = int(window_days)
    if has_data:
        relation = metrics_precision.window_relation_index(
            effective_density_score=density_score, contact_index=contact,
            continuity_index=continuity, reciprocity_index=reciprocity * 100.0,
            emotion_index=emotion_index, negative_index=negative_index,
            affection_score=affection_score,
        )
        interaction_index = density_score
    else:
        relation = 0.0
        interaction_index = 0.0
        emotion_index = 0.0
        negative_index = 0.0
        density = 0.0
        density_score = 0.0
    out = {
        "has_data": has_data,
        "window_days": window_days,
        "private_total": p_tot, "private_me": p_me, "private_other": p_other,
        "group_me": round(g_me, 3), "group_them": round(g_them, 3),
        "group_effective": round(g_eff, 3), "effective_private": round(p_eff, 3),
        "effective_count": round(effective_count, 3),
        "effective_density": density, "effective_density_weekly": density,
        "effective_density_score": density_score,
        "total_interaction": round(effective_count, 3), "base_closeness": round(effective_count, 3),
        "reciprocity": round(reciprocity, 4), "group_reciprocity": round(g_recip, 4),
        "balance": round(2.0 * min(p_me, p_other) / p_tot, 4) if p_tot > 0 else 0.0,
        "contact_index": round(contact, 1), "continuity_index": round(continuity, 1),
        "continuity_factor": round(continuity / 100.0, 4),
        "longest_gap_days": int(longest_gap),
        "active_days": int(active_count),
        "inactive_days": inactive_days,
        "affection_hits": int(aff_hits), "affection_score": affection_score,
        "emotion_index": round(emotion_index, 1), "negative_index": round(negative_index, 1),
        "negative_effect": neg_effect,
        "relation_index": round(relation, 1), "interaction_index": round(interaction_index, 1),
        "closeness": round(relation, 1),
    }
    for k in ("emotion_factor", "emotion_label", "emotion_self_index", "emotion_other_index",
              "emotion_self_factor", "emotion_self_label", "emotion_other_factor", "emotion_other_label",
              "negative_self_index", "negative_other_index", "positive_ratio", "life_ratio",
              "deep_ratio", "work_ratio", "neg_soft_ratio", "neg_conflict_ratio",
              "self_positive_ratio", "self_life_ratio", "self_deep_ratio", "self_work_ratio",
              "self_neg_soft_ratio", "self_neg_conflict_ratio", "other_positive_ratio",
              "other_life_ratio", "other_deep_ratio", "other_work_ratio",
              "other_neg_soft_ratio", "other_neg_conflict_ratio"):
        if k in emo:
            out[k] = emo[k]
    out["emotion_counts"] = emo.get("emotion_counts", {})
    return out


def _emotion_index(factor: float, cfg: Mapping[str, Any] | None = None) -> int:
    cfg = _scfg(cfg); ec = cfg["emotion"]
    emin, emax = float(ec["e_min"]), float(ec["e_max"])
    f = max(emin, min(emax, float(factor or 1.0)))
    if f >= 1.0:
        return max(50, min(100, int(round(50 + 50 * (f - 1.0) / max(0.01, emax - 1.0)))))
    return max(0, min(50, int(round(50 * (f - emin) / max(0.01, 1.0 - emin)))))


def _side_emotion_index(factor: float, cfg: Mapping[str, Any] | None = None) -> int:
    cfg = _scfg(cfg); ec = cfg["emotion"]
    smin, smax = float(ec["side_min"]), float(ec["side_max"])
    f = max(smin, min(smax, float(factor or 1.0)))
    if f >= 1.0:
        return max(50, min(100, int(round(50 + 50 * (f - 1.0) / max(0.01, smax - 1.0)))))
    return max(0, min(50, int(round(50 * (f - smin) / max(0.01, 1.0 - smin)))))


def _emotion_metrics(counts: Mapping[str, Any] | None, cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Bidirectional emotional warmth with configurable weights."""
    cfg = _scfg(cfg); ec = cfg["emotion"]
    c = counts or {}
    total = int(c.get("total") or 0)
    pos = int(c.get("positive") or 0)
    life = int(c.get("life") or 0)
    deep = int(c.get("deep") or 0)
    work = int(c.get("work") or 0)
    soft = int(c.get("neg_soft") or 0)
    conf = int(c.get("neg_conflict") or 0)
    me_total = int(c.get("me_total") or 0)
    me_pos = int(c.get("me_positive") or 0)
    me_life = int(c.get("me_life") or 0)
    me_deep = int(c.get("me_deep") or 0)
    me_work = int(c.get("me_work") or 0)
    me_soft = int(c.get("me_neg_soft") or 0)
    me_conf = int(c.get("me_neg_conflict") or 0)
    other_total = max(0, total - me_total)
    other_pos = max(0, pos - me_pos)
    other_life = max(0, life - me_life)
    other_deep = max(0, deep - me_deep)
    other_work = max(0, work - me_work)
    other_soft = max(0, soft - me_soft)
    other_conf = max(0, conf - me_conf)
    me = _side_emotion(me_total, me_pos, me_life, me_deep, me_work, me_soft, me_conf, cfg)
    other = _side_emotion(other_total, other_pos, other_life, other_deep, other_work, other_soft, other_conf, cfg)
    # One-sided text stream is not mutual warmth: do not let one side's positive
    # words saturate the bidirectional score when the other side never spoke.
    if total > 0 and (me_total <= 0 or other_total <= 0):
        factor = round(min(1.0, float(me["factor"]) * float(other["factor"])), 4)
    else:
        factor = round(max(float(ec["e_min"]), min(float(ec["e_max"]), float(me["factor"]) * float(other["factor"]))), 4)
    conflict_ratio = (conf / total) if total > 0 else 0.0
    if total <= 0:
        label = "—"
    elif me_total <= 0 or other_total <= 0:
        label = "样本不足"
    elif conf >= 5 and conflict_ratio >= 0.05:
        label = "冲突/对抗偏多"
    elif me["factor"] >= 1.35 and other["factor"] >= 1.35:
        label = "双向偏暖"
    elif factor >= 1.30 and min(me["factor"], other["factor"]) >= 1.10:
        label = "双向温暖"
    elif min(me["factor"], other["factor"]) < 0.70:
        label = "明显不对等"
    elif factor < 0.80:
        label = "偏严肃/冷"
    elif factor >= 1.05:
        label = "温和"
    else:
        label = "平和"
    out: dict[str, Any] = {
        "emotion_factor": factor, "emotion_label": label,
        "emotion_index": _emotion_index(factor, cfg),
        "emotion_self_factor": me["factor"], "emotion_self_label": me["label"],
        "emotion_self_index": _side_emotion_index(float(me["factor"]), cfg),
        "emotion_other_factor": other["factor"], "emotion_other_label": other["label"],
        "emotion_other_index": _side_emotion_index(float(other["factor"]), cfg),
        "positive_ratio": round(pos / total, 4) if total > 0 else 0.0,
        "life_ratio": round(life / total, 4) if total > 0 else 0.0,
        "deep_ratio": round(deep / total, 4) if total > 0 else 0.0,
        "work_ratio": round(work / total, 4) if total > 0 else 0.0,
        "neg_soft_ratio": round(soft / total, 4) if total > 0 else 0.0,
        "neg_conflict_ratio": round(conf / total, 4) if total > 0 else 0.0,
        "negative_index": _negative_index(soft, conf, total, cfg),
        "negative_self_index": me["negative_index"],
        "negative_other_index": other["negative_index"],
        "emotion_counts": {"total": total, "positive": pos, "life": life, "deep": deep,
                           "work": work, "neg_soft": soft, "neg_conflict": conf},
    }
    for side, obj in (("self", me), ("other", other)):
        for k in ("positive_ratio", "life_ratio", "deep_ratio", "work_ratio",
                  "neg_soft_ratio", "neg_conflict_ratio"):
            out[f"{side}_{k}"] = obj[k]
    out["self_emotion_counts"] = {"total": me_total, "positive": me_pos, "life": me_life,
                                  "deep": me_deep, "work": me_work, "neg_soft": me_soft, "neg_conflict": me_conf}
    out["other_emotion_counts"] = {"total": other_total, "positive": other_pos, "life": other_life,
                                   "deep": other_deep, "work": other_work, "neg_soft": other_soft, "neg_conflict": other_conf}
    return out


GROUP_PENALTY_GAMMA = 1.8
DEFAULT_WINDOW = "12m"
DAILY_RETENTION_DAYS = 4500  # retain daily buckets long enough for multi-year window trends
SCORE_WINDOWS = {
    "1m": {"label": "近 1 个月", "unit": "day", "days": 30, "trend": ("day", 30)},
    "3m": {"label": "近 3 个月", "unit": "day", "days": 90, "trend": ("week", 13)},
    "6m": {"label": "近 6 个月", "unit": "month", "months": 6, "trend": ("month", 6)},
    "12m": {"label": "近 12 个月", "unit": "month", "months": 12, "trend": ("month", 12)},
    "2y": {"label": "近 2 年", "unit": "month", "months": 24, "trend": ("quarter", 8)},
    "3y": {"label": "近 3 年", "unit": "month", "months": 36, "trend": ("quarter", 12)},
    "5y": {"label": "近 5 年", "unit": "month", "months": 60, "trend": ("quarter", 20)},
    "all": {"label": "全部", "unit": "all", "months": 0, "trend": ("year_all", 0)},
}
LEGACY_WINDOW_MAP = {"all": "all", "365": "12m", "730": "2y"}
INACTIVE_HALF_LIFE_DAYS = 365.0
RELATION_INDEX_MAX_C = 300000.0
EVENT_WEIGHTS = {"QUOTE": 1.6, "MENTION": 1.3, "CO_OCCUR": 1.0}


def _classify_recent_domain(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    work_hits = life_hits = neutral = 0
    work_samples: list[str] = []
    life_samples: list[str] = []
    for r in rows:
        txt = str(r["content"] or "").strip()
        if not txt or txt.startswith("["):
            neutral += 1
            continue
        wh = bool(_RECENT_WORK_RE.search(txt))
        lh = bool(_RECENT_LIFE_RE.search(txt))
        if wh:
            work_hits += 1
            if len(work_samples) < 2:
                work_samples.append(txt.replace("\n", " ")[:80])
        if lh:
            life_hits += 1
            if len(life_samples) < 2:
                life_samples.append(txt.replace("\n", " ")[:80])
        if not wh and not lh:
            neutral += 1
    total = work_hits + life_hits
    domain = ""
    if total:
        if work_hits >= 12 and life_hits >= 12 and min(work_hits, life_hits) / max(work_hits, life_hits) >= 0.45:
            domain = "mixed"
        elif work_hits >= 12 and work_hits >= life_hits * 2:
            domain = "work"
        elif life_hits >= 12 and life_hits >= work_hits * 2:
            domain = "life"
    return {"domain": domain, "work_hits": work_hits, "life_hits": life_hits,
            "neutral": neutral, "count": len(rows), "samples": work_samples[:2] + life_samples[:2]}


def _affiliation(key: Any) -> dict[str, str]:
    k = str(key or "").strip()
    if k in AFFILIATIONS:
        info = AFFILIATIONS[k]
        return {"key": k, "label": info["label"], "domain": info["domain"], "color": info["color"]}
    return {"key": "life:other", "label": AFFILIATIONS["life:other"]["label"], "domain": "life",
            "color": AFFILIATIONS["life:other"]["color"]}


def _default_affiliation(relation_type: str, pid: str = "") -> str:
    if pid == "me" or relation_type == "self":
        return "self"
    if relation_type in ("partner", "family", "daughter"):
        return "life:family"
    if relation_type == "friend":
        return "life:friends_misc"
    if relation_type in ("work", "old"):
        return "work:other"
    return "life:other"


def _relation_domain(kind: str) -> str:
    k = str(kind or "")
    if k in ("work", "old"):
        return "work"
    if k == "special":
        return "mixed"
    return "life"


def _group_domain(chat_id: Any, name: Any, member_domains: Sequence[str] | None = None) -> str:
    cid, nm = str(chat_id or ""), str(name or "").strip()
    if cid in _KNOWN_GROUP_DOMAIN:
        return _KNOWN_GROUP_DOMAIN[cid]
    # Unanimous member affiliations are the strongest signal (personal service
    # groups, numeric @chatroom groups, etc.).
    doms = {d for d in (member_domains or []) if d in ("work", "life")}
    if doms == {"life"}:
        return "life"
    if doms == {"work"}:
        return "work"
    numeric_only = bool(re.fullmatch(r"\d+(@chatroom)?", nm)) or not nm
    if not numeric_only:
        if _LIFE_GROUP_RE.search(nm) and not _WORK_GROUP_RE.search(nm):
            return "life"
        if _WORK_GROUP_RE.search(nm) and not _LIFE_GROUP_RE.search(nm):
            return "work"
    return "work"


def _now() -> int:
    return int(time.time())


def _iso_ts(ts: Any) -> str:
    try:
        n = int(ts)
        if n <= 0:
            return ""
        return time.strftime("%Y-%m-%d", time.localtime(n))
    except Exception:
        return ""


def _month_ts(ts: Any) -> str:
    s = _iso_ts(ts)
    return s[:7] if s else ""


def _json_load(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        val = json.loads(str(raw))
        return val if isinstance(val, type(default)) else default
    except Exception:
        return default


def _clean_str(v: Any, limit: int = 500) -> str:
    return re.sub(r"\s+", " ", str(v or "").replace("\r", " ").replace("\n", " ")).strip()[:limit]


def _clean_fields(raw: Any) -> dict[str, list[str]]:
    if isinstance(raw, str):
        raw = _json_load(raw, {})
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[str]] = {}
    for i, (k, v) in enumerate(raw.items()):
        if i >= MAX_FIELD_SECTIONS:
            break
        key = _clean_str(k, 40)
        if not key:
            continue
        if isinstance(v, str):
            lines = v.splitlines()
        elif isinstance(v, (list, tuple)):
            lines = []
            for item in v:
                if isinstance(item, (list, tuple)):
                    lines.append("：".join(_clean_str(x, 1500) for x in item))
                elif isinstance(item, dict):
                    lines.append("；".join(f"{_clean_str(a, 60)}：{_clean_str(b, 1200)}" for a, b in item.items()))
                else:
                    lines.append(str(item))
        elif isinstance(v, dict):
            lines = [f"{_clean_str(a, 60)}：{_clean_str(b, 1200)}" for a, b in v.items()]
        else:
            continue
        clean: list[str] = []
        total = 0
        for line in lines[:MAX_FIELD_LINES]:
            s = str(line).strip()
            if not s:
                continue
            s = s[:1200]
            if total + len(s) > MAX_FIELD_CHARS:
                s = s[: max(0, MAX_FIELD_CHARS - total)]
                if s:
                    clean.append(s)
                break
            clean.append(s)
            total += len(s)
        if clean:
            out[key] = clean
    return out


def _clean_tags(raw: Any) -> list[str]:
    if isinstance(raw, str):
        raw = [x.strip() for x in re.split(r"[,，;；\n]+", raw) if x.strip()]
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for x in raw:
        s = _clean_str(x, 32)
        if s and s not in out:
            out.append(s)
        if len(out) >= 24:
            break
    return out


# ---------------------------------------------------------------- hot caches
# Every /api/people/* GET used to construct a new PeopleStore and recompute the
# whole 9.5k-person aggregation (network 2-3 s, list 6.7 MB JSON).  These caches
# are keyed by the people.sqlite (+ WAL) mtime/size signature, so any write
# (including another process/refresh) invalidates them automatically.
_PEOPLE_CACHE_LOCK = threading.RLock()
_PEOPLE_CACHE: "OrderedDict[tuple, Any]" = OrderedDict()
_PEOPLE_CACHE_MAX = 16


def _people_cache_sig(path: Any) -> tuple:
    """Stable cache fingerprint: DB path + filesystem identity, NOT mtime/WAL size.

    3.3.4 hotfix: writes from person_activity/prewarm or normal WAL traffic must
    not invalidate every cached window/closeness/profile result. Explicit cache
    clears happen on refresh/POST mutations; a replaced DB file gets a new inode.
    """
    p = Path(path)
    try:
        st = p.stat()
        return (str(p), int(st.st_dev), int(st.st_ino))
    except OSError:
        return (str(p), None, None)


def _people_cache_get(key: tuple) -> Any:
    with _PEOPLE_CACHE_LOCK:
        hit = _PEOPLE_CACHE.get(key)
        if hit is not None:
            _PEOPLE_CACHE.move_to_end(key)
        return hit


def _people_cache_put(key: tuple, value: Any) -> Any:
    with _PEOPLE_CACHE_LOCK:
        _PEOPLE_CACHE[key] = value
        _PEOPLE_CACHE.move_to_end(key)
        while len(_PEOPLE_CACHE) > _PEOPLE_CACHE_MAX:
            _PEOPLE_CACHE.popitem(last=False)
    return value


def _clear_people_cache() -> None:
    with _PEOPLE_CACHE_LOCK:
        _PEOPLE_CACHE.clear()


# V5: warm the expensive all-person closeness + polar maps in the background as soon
# as the local web server starts, so the first person page is instant without adding
# any work to startup readiness (supervisor does not wait for this daemon thread).
_PREWARM_LOCK = threading.Lock()
_PREWARM_EVENTS: dict[str, threading.Event] = {}
_ACTIVITY_LOCKS_LOCK = threading.Lock()
_ACTIVITY_LOCKS: dict[str, threading.Lock] = {}
_CLOSENESS_LOCKS_LOCK = threading.Lock()
_CLOSENESS_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_POLAR_LOCKS_LOCK = threading.Lock()
_POLAR_LOCKS: dict[str, threading.Lock] = {}


def _closeness_lock_for(key: tuple[str, str]) -> threading.Lock:
    with _CLOSENESS_LOCKS_LOCK:
        lk = _CLOSENESS_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _CLOSENESS_LOCKS[key] = lk
        return lk


def _polar_lock_for(path: Any) -> threading.Lock:
    key = str(path or "")
    with _POLAR_LOCKS_LOCK:
        lk = _POLAR_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _POLAR_LOCKS[key] = lk
        return lk


def _activity_lock_for(path: Any) -> threading.Lock:
    key = str(path or "")
    with _ACTIVITY_LOCKS_LOCK:
        lk = _ACTIVITY_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _ACTIVITY_LOCKS[key] = lk
        return lk


def _prewarm_key(cfg: Any) -> str:
    work = getattr(getattr(cfg, "paths", None), "work_dir", "") or ""
    if work:
        return str(Path(work).expanduser().parent / "people" / "people.sqlite")
    return str(Path.home() / "Library/Application Support/Treemoir/people/people.sqlite")


def ensure_people_prewarm(cfg: Any) -> threading.Event:
    key = _prewarm_key(cfg)
    with _PREWARM_LOCK:
        ev = _PREWARM_EVENTS.get(key)
        if ev is not None:
            return ev
        ev = threading.Event()
        _PREWARM_EVENTS[key] = ev

    def _run() -> None:
        try:
            store = PeopleStore(cfg)
            try:
                # Lightweight background warm-up only: never triggers sync/embed/rebuild.
                store._closeness_all(DEFAULT_WINDOW)
                store._effective_polar_map()
                try:
                    store._activity_map()
                except Exception:  # noqa: BLE001 - activity prewarm is best-effort
                    pass
            finally:
                store.close()
        except Exception:  # noqa: BLE001 - prewarm must never break requests
            pass
        finally:
            ev.set()

    threading.Thread(target=_run, name="wca-people-prewarm", daemon=True).start()
    return ev


def wait_people_prewarm(cfg: Any, timeout: float = 3.0) -> None:
    ev = _PREWARM_EVENTS.get(_prewarm_key(cfg))
    if ev is not None:
        ev.wait(timeout)


def _brief_person(item: Mapping[str, Any]) -> dict[str, Any]:
    """Compact list item for opt-in `brief=1` (V2 list only renders these fields)."""
    out = {k: v for k, v in item.items() if k != "stats"}
    stats = item.get("stats") if isinstance(item.get("stats"), dict) else {}
    brief_stats: dict[str, Any] = {}
    if stats.get("last"):
        brief_stats["last"] = stats.get("last")
    if stats.get("last_ts"):
        brief_stats["lastTs"] = stats.get("last_ts")
    out["stats"] = brief_stats
    if isinstance(out.get("summary"), str) and len(out["summary"]) > 160:
        out["summary"] = out["summary"][:160]
    return out


class PeopleStore:
    def __init__(self, cfg: Any, db_path: str | Path | None = None):
        self.cfg = cfg
        root = Path(getattr(getattr(cfg, "paths", None), "work_dir", "") or Path.home() / "Library/Application Support/Treemoir/data")
        self.root = root.parent / "people"
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            self.root.chmod(0o700)
        except OSError:
            pass
        self.path = Path(db_path) if db_path else self.root / "people.sqlite"
        self.conn = self._connect()
        self._init_schema()
        self._seed_if_empty()
        self._migrate_affiliations()
        self._migrate_network_rules()
        ensure_dimension_schema(self.conn)
        self._sc_cfg = None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            self.path.chmod(0o600)
        except OSError:
            pass
        return conn

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS person_activity (
                person_id TEXT PRIMARY KEY,
                last_any_ts INTEGER NOT NULL DEFAULT 0,
                last_me_ts INTEGER NOT NULL DEFAULT 0,
                last_other_ts INTEGER NOT NULL DEFAULT 0,
                total INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS group_metrics (
                chat_id TEXT PRIMARY KEY,
                name TEXT DEFAULT '',
                member_count INTEGER NOT NULL DEFAULT 0,
                my_messages INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS persons (
                id TEXT PRIMARY KEY,
                rank INTEGER,
                name TEXT NOT NULL,
                display_name TEXT DEFAULT '',
                short_name TEXT DEFAULT '',
                wxid TEXT,
                chat_id TEXT,
                relation_type TEXT NOT NULL DEFAULT 'other',
                relation_label TEXT DEFAULT '',
                confidence TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                fields_json TEXT NOT NULL DEFAULT '{}',
                stats_json TEXT NOT NULL DEFAULT '{}',
                evidence_json TEXT NOT NULL DEFAULT '[]',
                tags_json TEXT NOT NULL DEFAULT '[]',
                source TEXT DEFAULT '',
                affiliation TEXT NOT NULL DEFAULT '',
                is_self INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                person_id TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
                alias TEXT NOT NULL,
                kind TEXT DEFAULT 'alias',
                group_id TEXT DEFAULT '',
                first_seen TEXT DEFAULT '',
                last_seen TEXT DEFAULT '',
                count INTEGER DEFAULT 0,
                note TEXT DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS aliases_person_idx ON aliases(person_id);
            CREATE TABLE IF NOT EXISTS person_groups (
                person_id TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
                chat_id TEXT NOT NULL,
                group_name TEXT DEFAULT '',
                msg_count INTEGER NOT NULL DEFAULT 0,
                rank INTEGER,
                group_nickname TEXT DEFAULT '',
                role TEXT DEFAULT '',
                first_seen TEXT DEFAULT '',
                last_seen TEXT DEFAULT '',
                note TEXT DEFAULT '',
                PRIMARY KEY (person_id, chat_id)
            );
            CREATE TABLE IF NOT EXISTS groups (
                id TEXT PRIMARY KEY,
                chat_id TEXT,
                name TEXT NOT NULL,
                summary TEXT DEFAULT '',
                stats_json TEXT NOT NULL DEFAULT '{}',
                fields_json TEXT NOT NULL DEFAULT '{}',
                tags_json TEXT NOT NULL DEFAULT '[]',
                evidence_json TEXT NOT NULL DEFAULT '[]',
                source TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS relationships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id TEXT NOT NULL,
                target_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'other',
                label TEXT DEFAULT '',
                strength REAL NOT NULL DEFAULT 0.5,
                tier TEXT DEFAULT 'B',
                confirmed INTEGER NOT NULL DEFAULT 0,
                note TEXT DEFAULT '',
                evidence_json TEXT NOT NULL DEFAULT '[]',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                UNIQUE(source_id, target_id, kind)
            );
            CREATE INDEX IF NOT EXISTS rel_source_idx ON relationships(source_id);
            CREATE INDEX IF NOT EXISTS rel_target_idx ON relationships(target_id);
            CREATE TABLE IF NOT EXISTS group_events (
                chat_id TEXT NOT NULL,
                src TEXT NOT NULL,
                dst TEXT NOT NULL,
                event_type TEXT NOT NULL,
                events INTEGER NOT NULL DEFAULT 0,
                weight REAL NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, src, dst, event_type)
            );
            CREATE INDEX IF NOT EXISTS group_events_src_idx ON group_events(src);
            CREATE INDEX IF NOT EXISTS group_events_dst_idx ON group_events(dst);
            CREATE TABLE IF NOT EXISTS group_person_metrics (
                chat_id TEXT NOT NULL,
                person_id TEXT NOT NULL,
                turns REAL NOT NULL DEFAULT 0,
                bonus REAL NOT NULL DEFAULT 0,
                effective REAL NOT NULL DEFAULT 0,
                quote_sent INTEGER NOT NULL DEFAULT 0,
                quote_recv INTEGER NOT NULL DEFAULT 0,
                mention_sent INTEGER NOT NULL DEFAULT 0,
                mention_recv INTEGER NOT NULL DEFAULT 0,
                cooc INTEGER NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, person_id)
            );
            CREATE INDEX IF NOT EXISTS gpm_person_idx ON group_person_metrics(person_id);
            CREATE TABLE IF NOT EXISTS group_person_monthly (
                chat_id TEXT NOT NULL,
                person_id TEXT NOT NULL,
                ym TEXT NOT NULL,
                turns REAL NOT NULL DEFAULT 0,
                bonus REAL NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, person_id, ym)
            );
            CREATE INDEX IF NOT EXISTS gpm_monthly_person_idx ON group_person_monthly(person_id);
            CREATE TABLE IF NOT EXISTS group_person_daily (
                chat_id TEXT NOT NULL,
                person_id TEXT NOT NULL,
                day TEXT NOT NULL,
                turns REAL NOT NULL DEFAULT 0,
                bonus REAL NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, person_id, day)
            );
            CREATE INDEX IF NOT EXISTS gpd_day_idx ON group_person_daily(day);
            CREATE TABLE IF NOT EXISTS group_pair_monthly (
                chat_id TEXT NOT NULL,
                src TEXT NOT NULL,
                dst TEXT NOT NULL,
                ym TEXT NOT NULL,
                events INTEGER NOT NULL DEFAULT 0,
                weight REAL NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, src, dst, ym)
            );
            CREATE INDEX IF NOT EXISTS gpm_pair_src_idx ON group_pair_monthly(src, ym);
            CREATE INDEX IF NOT EXISTS gpm_pair_dst_idx ON group_pair_monthly(dst, ym);
            CREATE TABLE IF NOT EXISTS group_pair_daily (
                chat_id TEXT NOT NULL,
                src TEXT NOT NULL,
                dst TEXT NOT NULL,
                day TEXT NOT NULL,
                events INTEGER NOT NULL DEFAULT 0,
                weight REAL NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, src, dst, day)
            );
            CREATE INDEX IF NOT EXISTS gpd_pair_src_idx ON group_pair_daily(src, day);
            CREATE INDEX IF NOT EXISTS gpd_pair_dst_idx ON group_pair_daily(dst, day);
            CREATE TABLE IF NOT EXISTS private_monthly (
                person_id TEXT NOT NULL,
                ym TEXT NOT NULL,
                total INTEGER NOT NULL DEFAULT 0,
                me INTEGER NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (person_id, ym)
            );
            CREATE TABLE IF NOT EXISTS private_daily (
                person_id TEXT NOT NULL,
                day TEXT NOT NULL,
                total INTEGER NOT NULL DEFAULT 0,
                me INTEGER NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (person_id, day)
            );
            CREATE INDEX IF NOT EXISTS private_daily_day_idx ON private_daily(day);
            CREATE TABLE IF NOT EXISTS person_emotion (
                person_id TEXT PRIMARY KEY,
                total INTEGER NOT NULL DEFAULT 0,
                positive INTEGER NOT NULL DEFAULT 0,
                life INTEGER NOT NULL DEFAULT 0,
                deep INTEGER NOT NULL DEFAULT 0,
                work INTEGER NOT NULL DEFAULT 0,
                neg_soft INTEGER NOT NULL DEFAULT 0,
                neg_conflict INTEGER NOT NULL DEFAULT 0,
                me_total INTEGER NOT NULL DEFAULT 0,
                me_positive INTEGER NOT NULL DEFAULT 0,
                me_life INTEGER NOT NULL DEFAULT 0,
                me_deep INTEGER NOT NULL DEFAULT 0,
                me_work INTEGER NOT NULL DEFAULT 0,
                me_neg_soft INTEGER NOT NULL DEFAULT 0,
                me_neg_conflict INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS person_emotion_monthly (
                person_id TEXT NOT NULL,
                ym TEXT NOT NULL,
                total INTEGER NOT NULL DEFAULT 0,
                positive INTEGER NOT NULL DEFAULT 0,
                life INTEGER NOT NULL DEFAULT 0,
                deep INTEGER NOT NULL DEFAULT 0,
                work INTEGER NOT NULL DEFAULT 0,
                neg_soft INTEGER NOT NULL DEFAULT 0,
                neg_conflict INTEGER NOT NULL DEFAULT 0,
                me_total INTEGER NOT NULL DEFAULT 0,
                me_positive INTEGER NOT NULL DEFAULT 0,
                me_life INTEGER NOT NULL DEFAULT 0,
                me_deep INTEGER NOT NULL DEFAULT 0,
                me_work INTEGER NOT NULL DEFAULT 0,
                me_neg_soft INTEGER NOT NULL DEFAULT 0,
                me_neg_conflict INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (person_id, ym)
            );
            CREATE TABLE IF NOT EXISTS person_emotion_daily (
                person_id TEXT NOT NULL,
                day TEXT NOT NULL,
                total INTEGER NOT NULL DEFAULT 0,
                positive INTEGER NOT NULL DEFAULT 0,
                life INTEGER NOT NULL DEFAULT 0,
                deep INTEGER NOT NULL DEFAULT 0,
                work INTEGER NOT NULL DEFAULT 0,
                neg_soft INTEGER NOT NULL DEFAULT 0,
                neg_conflict INTEGER NOT NULL DEFAULT 0,
                me_total INTEGER NOT NULL DEFAULT 0,
                me_positive INTEGER NOT NULL DEFAULT 0,
                me_life INTEGER NOT NULL DEFAULT 0,
                me_deep INTEGER NOT NULL DEFAULT 0,
                me_work INTEGER NOT NULL DEFAULT 0,
                me_neg_soft INTEGER NOT NULL DEFAULT 0,
                me_neg_conflict INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (person_id, day)
            );
            CREATE INDEX IF NOT EXISTS ped_day_idx ON person_emotion_daily(day);
            CREATE TABLE IF NOT EXISTS person_affinity (
                a TEXT NOT NULL,
                b TEXT NOT NULL,
                weight REAL NOT NULL DEFAULT 0,
                groups INTEGER NOT NULL DEFAULT 0,
                events REAL NOT NULL DEFAULT 0,
                quote INTEGER NOT NULL DEFAULT 0,
                mention INTEGER NOT NULL DEFAULT 0,
                cooc INTEGER NOT NULL DEFAULT 0,
                last_ts INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (a, b)
            );
            CREATE TABLE IF NOT EXISTS person_layout (
                person_id TEXT PRIMARY KEY,
                community TEXT NOT NULL DEFAULT '',
                community_size INTEGER NOT NULL DEFAULT 0,
                hub_ratio REAL NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS person_semantic (
                person_id TEXT PRIMARY KEY,
                model TEXT NOT NULL DEFAULT '',
                dim INTEGER NOT NULL DEFAULT 0,
                vec BLOB NOT NULL,
                sample_chunks INTEGER NOT NULL DEFAULT 0,
                fingerprint TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        cols = {str(r["name"]) for r in self.conn.execute("PRAGMA table_info(persons)").fetchall()}
        if "affiliation" not in cols:
            self.conn.execute("ALTER TABLE persons ADD COLUMN affiliation TEXT NOT NULL DEFAULT ''")
        for table, col in (("private_monthly", "last_ts"), ("group_person_monthly", "last_ts")):
            cols = {str(r["name"]) for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
        for table in ("person_emotion", "person_emotion_monthly"):
            emo_cols = {str(r["name"]) for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col in ("neg_soft", "neg_conflict", "me_neg_soft", "me_neg_conflict",
                        "me_total", "me_positive", "me_life", "me_deep", "me_work"):
                if col not in emo_cols:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
        try:
            from .people_ai import ensure_schema as _ensure_ai_schema
            _ensure_ai_schema(self.conn)
        except Exception:
            pass
        try:
            row_v = self.conn.execute("SELECT value FROM meta WHERE key='metrics_precision_version'").fetchone()
            cur_v = json.loads(row_v["value"]) if row_v else None
            if cur_v != metrics_precision.METRICS_PRECISION_VERSION:
                self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                                  ("metrics_precision_version", json.dumps(metrics_precision.METRICS_PRECISION_VERSION)))
        except Exception:
            pass
        self.conn.commit()

    def affiliations(self) -> list[dict[str, str]]:
        return [{"key": k, **v} for k, v in AFFILIATIONS.items()]

    def _migrate_affiliations(self) -> None:
        seed_map: dict[str, str] = {}
        seed_path = Path(__file__).with_name("people_seed.json")
        if seed_path.is_file():
            try:
                data = json.loads(seed_path.read_text(encoding="utf-8"))
                for p in data.get("persons") or []:
                    pid, aff = _clean_str(p.get("id"), 80), _clean_str(p.get("affiliation"), 60)
                    if pid and aff in AFFILIATIONS:
                        seed_map[pid] = aff
            except Exception:
                pass
        rows = self.conn.execute("SELECT id,relation_type,affiliation FROM persons").fetchall()
        now = _now()
        changed = 0
        for r in rows:
            pid = str(r["id"])
            cur = str(r["affiliation"] or "").strip()
            if cur in AFFILIATIONS:
                continue
            aff = seed_map.get(pid) or _default_affiliation(str(r["relation_type"] or "other"), pid)
            self.conn.execute("UPDATE persons SET affiliation=?,updated_at=? WHERE id=?", (aff, now, pid))
            changed += 1
        if changed:
            self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('affiliations_migrated_at',?)", (json.dumps({"at": now, "changed": changed}),))
            self.conn.commit()

    def _migrate_network_rules(self) -> None:
        # v2: explicit / inferred relationship lines are removed.  Only
        # shared-group association lines are drawn; all seeded relationship
        # rows are cleared once for existing databases.
        row = self.conn.execute("SELECT value FROM meta WHERE key='network_rules_version'").fetchone()
        try:
            ver = int(json.loads(row["value"])) if row else 0
        except Exception:
            ver = 0
        if ver >= 2:
            return
        self.conn.execute("DELETE FROM relationships")
        self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('network_rules_version','2')")
        self.conn.commit()

    def _seed_if_empty(self) -> None:
        row = self.conn.execute("SELECT count(*) FROM persons").fetchone()
        if row and int(row[0]) > 0:
            return
        seed_path = Path(__file__).with_name("people_seed.json")
        if not seed_path.is_file():
            return
        data = json.loads(seed_path.read_text(encoding="utf-8"))
        now = _now()
        with self.conn:
            for p in data.get("persons") or []:
                pid = _clean_str(p.get("id"), 80)
                name = _clean_str(p.get("name"), 120)
                if not pid or not name:
                    continue
                fields = _clean_fields(p.get("fields") or {})
                stats = p.get("stats") if isinstance(p.get("stats"), dict) else {}
                relation_type = _clean_str(p.get("relation_type") or "other", 30) or "other"
                aff = _clean_str(p.get("affiliation"), 60)
                if aff not in AFFILIATIONS:
                    aff = _default_affiliation(relation_type, pid)
                self.conn.execute(
                    "INSERT OR IGNORE INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,"
                    "relation_type,relation_label,confidence,summary,fields_json,stats_json,evidence_json,"
                    "tags_json,source,affiliation,is_self,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        pid, p.get("rank"), name, _clean_str(p.get("display_name") or p.get("short_name") or name, 120),
                        _clean_str(p.get("short_name") or name, 80), _clean_str(p.get("wxid"), 120) or None,
                        _clean_str(p.get("chat_id"), 120) or None, relation_type,
                        _clean_str(p.get("relation_label"), 120), _clean_str(p.get("confidence"), 5),
                        str(p.get("summary") or "")[:2000], json.dumps(fields, ensure_ascii=False),
                        json.dumps(stats, ensure_ascii=False), json.dumps(p.get("evidence") or [], ensure_ascii=False),
                        json.dumps(_clean_tags(p.get("tags")), ensure_ascii=False), _clean_str(p.get("source"), 60),
                        aff, 1 if relation_type == "self" or pid == "me" else 0, now, now,
                    ),
                )
                for a in p.get("aliases") or []:
                    if not isinstance(a, dict) or not _clean_str(a.get("alias"), 120):
                        continue
                    self.conn.execute(
                        "INSERT INTO aliases(person_id,alias,kind,group_id,first_seen,last_seen,count,note) VALUES(?,?,?,?,?,?,?,?)",
                        (pid, _clean_str(a.get("alias"), 120), _clean_str(a.get("kind") or "alias", 30),
                         _clean_str(a.get("group_id"), 120), _clean_str(a.get("first_seen"), 40),
                         _clean_str(a.get("last_seen"), 40), int(a.get("count") or 0), _clean_str(a.get("note"), 300)),
                    )
            for g in data.get("groups") or []:
                gid = _clean_str(g.get("id"), 80)
                if not gid:
                    continue
                self.conn.execute(
                    "INSERT OR IGNORE INTO groups(id,chat_id,name,summary,stats_json,fields_json,tags_json,evidence_json,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (gid, _clean_str(g.get("chat_id"), 120) or None, _clean_str(g.get("name"), 120), str(g.get("summary") or "")[:1000],
                     json.dumps(g.get("stats") or {}, ensure_ascii=False), json.dumps(_clean_fields(g.get("fields") or {}), ensure_ascii=False),
                     json.dumps(_clean_tags(g.get("tags")), ensure_ascii=False), json.dumps(g.get("evidence") or [], ensure_ascii=False),
                     _clean_str(g.get("source"), 60), now, now),
                )
            for r in data.get("relationships") or []:
                a, b = _clean_str(r.get("source_id"), 80), _clean_str(r.get("target_id"), 80)
                if not a or not b or a == b:
                    continue
                kind = _clean_str(r.get("kind") or "other", 20)
                self.conn.execute(
                    "INSERT OR IGNORE INTO relationships(source_id,target_id,kind,label,strength,tier,confirmed,note,evidence_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (a, b, kind, _clean_str(r.get("label"), 160), max(0.0, min(1.0, float(r.get("strength") or 0.5))),
                     _clean_str(r.get("tier") or "B", 5), 1 if r.get("confirmed") else 0, str(r.get("note") or "")[:2000],
                     json.dumps(r.get("evidence") or [], ensure_ascii=False), now, now),
                )
            self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('seeded_at',?)", (str(now),))
        self.conn.commit()

    # ---------------------------------------------------------------- reads
    def categories(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT relation_type, count(*) n FROM persons GROUP BY relation_type").fetchall()
        counts = {str(r["relation_type"]): int(r["n"]) for r in rows}
        return [{"key": k, "label": v, "count": counts.get(k, 0)} for k, v in CATEGORY_LABELS.items() if counts.get(k, 0) or k != "self"]

    def overview(self) -> dict[str, Any]:
        p = int(self.conn.execute("SELECT count(*) FROM persons").fetchone()[0])
        g = int(self.conn.execute("SELECT count(*) FROM groups").fetchone()[0])
        r = int(self.conn.execute("SELECT count(*) FROM relationships").fetchone()[0])
        grp_links = int(self.conn.execute("SELECT count(*) FROM person_groups").fetchone()[0])
        persons = self.conn.execute("SELECT id,rank,name,short_name,display_name,relation_type,relation_label,confidence,summary,stats_json,tags_json,fields_json,is_self,source FROM persons").fetchall()
        with_fields = 0
        total_msgs = 0
        for row in persons:
            fields = _json_load(row["fields_json"], {})
            stats = _json_load(row["stats_json"], {})
            if len(fields) >= 4:
                with_fields += 1
            try:
                total_msgs += int(stats.get("total") or 0)
            except Exception:
                pass
        return {
            "persons": p, "groups": g, "relationships": r, "group_links": grp_links,
            "with_fields": with_fields, "total_messages": total_msgs,
            "categories": self.categories(),
            "updated": self.meta("last_refresh"),
        }

    def meta(self, key: str) -> Any:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["value"])
        except Exception:
            return row["value"]

    def set_meta(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                          (key, json.dumps(value, ensure_ascii=False)))
        self.conn.commit()

    def get_scoring_config(self) -> dict[str, Any]:
        if getattr(self, "_sc_cfg", None) is None:
            self._sc_cfg = merge_scoring_config(self.meta("scoring_config") if isinstance(self.meta("scoring_config"), Mapping) else None)
        return self._sc_cfg

    def save_scoring_config(self, updates: Mapping[str, Any]) -> dict[str, Any]:
        merged = merge_scoring_config(self.get_scoring_config(), updates or {})
        self.set_meta("scoring_config", merged)
        self._sc_cfg = merged
        return merged

    def _person_summary(self, row: sqlite3.Row) -> dict[str, Any]:
        stats = _json_load(row["stats_json"], {})
        tags = _json_load(row["tags_json"], [])
        fields = _json_load(row["fields_json"], {})
        aff = _affiliation(row["affiliation"] if "affiliation" in row.keys() else _default_affiliation(row["relation_type"], row["id"]))
        return {
            "id": row["id"], "rank": row["rank"], "name": row["name"],
            "display_name": row["display_name"] or row["short_name"] or row["name"],
            "short_name": row["short_name"] or row["display_name"] or row["name"],
            "wxid": row["wxid"], "chat_id": row["chat_id"],
            "relation_type": row["relation_type"],
            "relation_type_label": CATEGORY_LABELS.get(row["relation_type"], row["relation_type"]),
            "relation_label": row["relation_label"] or CATEGORY_LABELS.get(row["relation_type"], ""),
            "confidence": row["confidence"] or "",
            "summary": row["summary"] or "",
            "affiliation": aff["key"], "affiliation_label": aff["label"],
            "affiliation_domain": aff["domain"], "affiliation_color": aff["color"],
            "stats": stats, "tags": tags, "is_self": bool(row["is_self"]),
            "source": row["source"] or "",
            "field_count": len(fields) if isinstance(fields, dict) else 0,
            "total": int(stats.get("total") or 0),
            "group_total": int(stats.get("group_total") or 0),
        }

    def list_persons(self, q: str = "", category: str = "", tag: str = "", sort: str = "rank",
                     relation: str = "", group_only: bool = False, has_note: bool = False,
                     has_ai: bool = False, window: str = "12m") -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM persons").fetchall()
        out = []
        ql = (q or "").strip().lower()
        alias_map: dict[str, list[str]] = {}
        if ql:
            for r in self.conn.execute("SELECT person_id, alias FROM aliases"):
                alias_map.setdefault(str(r["person_id"]), []).append(str(r["alias"] or ""))
        group_ids: set[str] = set()
        if group_only:
            try:
                group_ids = {str(r["person_id"]) for r in self.conn.execute("SELECT DISTINCT person_id FROM person_groups")}
            except sqlite3.Error:
                group_ids = set()
        ai_ids: set[str] = set()
        if has_ai:
            try:
                for r in self.conn.execute(
                    "SELECT person_id FROM person_ai WHERE status='ok' AND result_json NOT IN ('', '{}')"
                ):
                    ai_ids.add(str(r["person_id"]))
                try:
                    cleared = {str(r["person_id"]) for r in self.conn.execute(
                        "SELECT person_id FROM person_ai_state WHERE cleared=1")}
                    ai_ids -= cleared
                except sqlite3.Error:
                    pass
            except sqlite3.Error:
                ai_ids = set()
        remark_ids: set[str] = set()
        if has_note:
            try:
                remark_ids = {str(r["person_id"]) for r in self.conn.execute(
                    "SELECT DISTINCT person_id FROM aliases WHERE kind='remark' AND alias != ''")}
            except sqlite3.Error:
                remark_ids = set()
        rel_group = RELATION_FILTER_GROUPS.get((relation or "").strip().lower())
        mode = self._normalize_window(window)
        activity = self._activity_map() if sort in ("recent_me", "recent_other") else {}
        density_map: dict[str, float] = {}
        closeness_map: dict[str, dict[str, Any]] = {}
        if sort == "density":
            density_map, _ = self._window_density_all(mode)
        elif sort == "closeness":
            closeness_map = self._closeness_all(mode)
        rows_by_id = {str(r["id"]): r for r in rows}
        for row in rows:
            if category and row["relation_type"] != category:
                continue
            if rel_group is not None and row["relation_type"] not in rel_group:
                continue
            item = self._person_summary(row)
            if tag and tag not in item["tags"]:
                continue
            if group_only and str(row["id"]) not in group_ids:
                continue
            if has_ai and str(row["id"]) not in ai_ids:
                continue
            if has_note:
                has_text = bool(str(row["summary"] or "").strip()) or bool(str(row["relation_label"] or "").strip())
                if not has_text and str(row["id"]) not in remark_ids:
                    continue
            if ql:
                aliases = alias_map.get(str(row["id"]), [])
                hay = " ".join([str(x or "") for x in (row["name"], row["display_name"], row["short_name"], row["wxid"], row["chat_id"], row["relation_label"], row["summary"])] + [str(x) for x in item["tags"]] + aliases).lower()
                if ql not in hay:
                    continue
            out.append(item)
        def act_ts(pid: str, field: str) -> int:
            if pid in activity:
                return int(activity[pid].get(field) or 0)
            raw = rows_by_id.get(pid)
            if not raw:
                return 0
            try:
                st = _json_load(raw["stats_json"], {})
            except Exception:
                st = {}
            return int(st.get(field) or st.get(f"last_{'me' if field == 'last_me_ts' else 'other'}_ts") or 0)

        def key(x):
            pid = str(x["id"])
            rank = x.get("rank")
            tie = (0 if x.get("is_self") else 1, rank if rank is not None else 9999, str(x["display_name"]))
            if sort == "total":
                return (0 if x["total"] > 0 else 1, -x["total"], -(rank or 9999), str(x["display_name"]))
            if sort == "name":
                return (str(x["display_name"]),)
            if sort == "recent":
                ts = int((x.get("stats") or {}).get("last_ts") or 0)
                if pid in activity:
                    ts = max(ts, int(activity[pid].get("last_any_ts") or 0))
                return (0 if ts > 0 else 1, -ts, tie)
            if sort == "recent_me":
                ts = act_ts(pid, "last_me_ts")
                return (0 if ts > 0 else 1, -ts, tie)
            if sort == "recent_other":
                ts = act_ts(pid, "last_other_ts")
                return (0 if ts > 0 else 1, -ts, tie)
            if sort == "density":
                d = float(density_map.get(pid, 0.0))
                return (0 if d > 0 else 1, -d, tie)
            if sort == "closeness":
                cl = closeness_map.get(pid) or {}
                score = float(cl.get("closeness") or cl.get("relation_index") or 0.0)
                return (0 if score > 0 else 1, -score, tie)
            return (0 if x.get("is_self") else 1, rank if rank is not None else 9999, -x["total"], str(x["display_name"]))
        out.sort(key=key)
        return out

    def _effective_polar_one(self, pid: str, row: Mapping[str, Any]) -> dict[str, Any]:
        """Single-person effective affiliation/polar fields without building the full map."""
        stored_key = str(row["affiliation"] or _default_affiliation(row["relation_type"], pid))
        stored = _affiliation(stored_key)
        if stored["domain"] == "self":
            return {"affiliation": stored["key"], "affiliation_label": stored["label"],
                    "affiliation_domain": stored["domain"], "affiliation_color": stored["color"],
                    "polar_class": "self", "layout_cluster": stored["key"],
                    "stored_affiliation": stored["key"], "stored_affiliation_label": stored["label"],
                    "stored_affiliation_domain": stored["domain"], "stored_affiliation_color": stored["color"],
                    "recent_domain": ""}
        if str(row["source"] or "") != "auto":
            polar_class = "other" if stored["key"] in _OTHER_AFFILIATIONS else stored["domain"]
            return {"affiliation": stored["key"], "affiliation_label": stored["label"],
                    "affiliation_domain": stored["domain"], "affiliation_color": stored["color"],
                    "polar_class": polar_class, "layout_cluster": stored["key"],
                    "stored_affiliation": stored["key"], "stored_affiliation_label": stored["label"],
                    "stored_affiliation_domain": stored["domain"], "stored_affiliation_color": stored["color"],
                    "recent_domain": ""}
        groups = self.conn.execute(
            "SELECT chat_id,group_name,msg_count FROM person_groups WHERE person_id=?", (pid,)).fetchall()
        anchor = None
        if groups:
            cids = [str(g["chat_id"]) for g in groups]
            qs = ",".join("?" for _ in cids)
            try:
                anchors = self.conn.execute(
                    "SELECT pg.chat_id, pg.msg_count, p.affiliation FROM person_groups pg "
                    "JOIN persons p ON p.id = pg.person_id WHERE pg.chat_id IN (" + qs + ") "
                    "AND p.id != ? AND p.source != 'auto' AND p.affiliation NOT IN ('life:other','work:other')",
                    cids + [pid]).fetchall()
            except sqlite3.Error:
                anchors = []
            scores: dict[str, float] = {}
            counts: dict[str, int] = {}
            for g in groups:
                counts[str(g["chat_id"])] = int(g["msg_count"] or 0)
            for a in anchors:
                cid = str(a["chat_id"]); aff_key = str(a["affiliation"] or "")
                cm = int(a["msg_count"] or 0); cnt = counts.get(cid, 0)
                scores[aff_key] = scores.get(aff_key, 0.0) + min(cnt, max(1, cm))
            if scores:
                anchor = max(scores.items(), key=lambda kv: (kv[1], kv[0]))[0]
        if anchor:
            eff = _affiliation(anchor)
            polar_class = "other" if anchor in _OTHER_AFFILIATIONS else eff["domain"]
            layout_cluster = anchor
        else:
            eff = stored
            polar_class = stored["domain"] if stored["domain"] in ("life", "work") else "life"
            layout_cluster = stored["key"]
        return {"affiliation": eff["key"], "affiliation_label": eff["label"],
                "affiliation_domain": eff["domain"], "affiliation_color": eff["color"],
                "polar_class": polar_class, "layout_cluster": layout_cluster,
                "stored_affiliation": stored["key"], "stored_affiliation_label": stored["label"],
                "stored_affiliation_domain": stored["domain"], "stored_affiliation_color": stored["color"],
                "recent_domain": ""}

    def _build_single_closeness(self, pid: str, mode: str, row: Mapping[str, Any],
                                wp: Mapping[str, Any] | None) -> dict[str, Any]:
        """Assemble the legacy closeness field set for ONE person from wp (no full scan)."""
        if not wp:
            return {}
        cfg = self.get_scoring_config()
        now_ts = _now()
        half_life = float(cfg["recency"]["half_life_days"])
        has = bool(wp.get("has_data"))
        p_me = float(wp.get("private_me") or 0.0)
        p_other = float(wp.get("private_other") or 0.0)
        g_me = float(wp.get("group_me") or 0.0)
        g_them = float(wp.get("group_them") or 0.0)
        dir_me_inter = float(_closeness_index(p_me + g_me, cfg))
        dir_them_inter = float(_closeness_index(p_other + g_them, cfg))
        emo_self = int(round(float(wp.get("emotion_self_index") or 0)))
        emo_other = int(round(float(wp.get("emotion_other_index") or 0)))
        neg_self = int(round(float(wp.get("negative_self_index") or 0)))
        neg_other = int(round(float(wp.get("negative_other_index") or 0)))
        rel_me = float(_relation_index_from_parts(int(round(dir_me_inter)), emo_self, 1.0, neg_self, cfg)) if has else 0.0
        rel_them = float(_relation_index_from_parts(int(round(dir_them_inter)), emo_other, 1.0, neg_other, cfg)) if has else 0.0
        last_group_ts = int(wp.get("last_group_window_ts") or 0)
        last_private_ts = int(wp.get("last_private_window_ts") or 0)
        last_contact = max(last_group_ts, last_private_ts)
        if last_contact > 0:
            inactive_old = max(0, int((now_ts - last_contact) / 86400))
            recency_factor = round(0.5 ** (inactive_old / half_life), 6) if half_life > 0 else 0.0
        else:
            recency_factor = 0.0
        source = "群聊" if last_group_ts > last_private_ts else ("私聊" if last_private_ts > 0 else "")
        out: dict[str, Any] = {
            "private_score": int(wp.get("private_total") or 0),
            "group_score": round(float(wp.get("group_effective") or 0.0), 3),
            "group_me": round(g_me, 3), "group_them": round(g_them, 3),
            "group_reciprocity": round(float(wp.get("group_reciprocity") or 0.0), 4),
            "group_effective": round(float(wp.get("group_effective") or 0.0), 3),
            "total_interaction": wp.get("total_interaction", 0),
            "reciprocity": wp.get("reciprocity", 0),
            "effective_private": wp.get("effective_private", 0),
            "negative_effect": wp.get("negative_effect", 0),
            "historical_index": int(round(float(wp.get("relation_index") or 0))),
            "recent_index": 0,
            "continuity_factor": wp.get("continuity_factor", 1.0 if not has else 0.0),
            "active_months": 0,
            "closeness_multiplier": 0,
            "base_closeness": wp.get("base_closeness", 0),
            "recency_factor": recency_factor,
            "recency_effective": 1.0 if mode == "all" else recency_factor,
            "inactive_days": wp.get("inactive_days"),
            "inactive_half_life": half_life,
            "emotion_factor": wp.get("emotion_factor", 1),
            "emotion_label": wp.get("emotion_label", "—"),
            "emotion_index": wp.get("emotion_index", 50),
            "emotion_self_index": wp.get("emotion_self_index", 50),
            "emotion_other_index": wp.get("emotion_other_index", 50),
            "negative_index": wp.get("negative_index", 0),
            "negative_self_index": wp.get("negative_self_index", 0),
            "negative_other_index": wp.get("negative_other_index", 0),
            "relation_index": wp.get("relation_index", 0),
            "interaction_index": wp.get("interaction_index", 0),
            "relation_me_to_them": rel_me, "relation_them_to_me": rel_them,
            "interaction_me_to_them": dir_me_inter, "interaction_them_to_me": dir_them_inter,
            "contact_index": wp.get("contact_index", 0),
            "emotion_self_factor": wp.get("emotion_self_factor", 1),
            "emotion_self_label": wp.get("emotion_self_label", "—"),
            "emotion_other_factor": wp.get("emotion_other_factor", 1),
            "emotion_other_label": wp.get("emotion_other_label", "—"),
            "positive_ratio": wp.get("positive_ratio", 0), "life_ratio": wp.get("life_ratio", 0),
            "deep_ratio": wp.get("deep_ratio", 0), "work_ratio": wp.get("work_ratio", 0),
            "neg_soft_ratio": wp.get("neg_soft_ratio", 0), "neg_conflict_ratio": wp.get("neg_conflict_ratio", 0),
            "self_positive_ratio": wp.get("self_positive_ratio", 0), "self_life_ratio": wp.get("self_life_ratio", 0),
            "self_deep_ratio": wp.get("self_deep_ratio", 0), "self_work_ratio": wp.get("self_work_ratio", 0),
            "self_neg_soft_ratio": wp.get("self_neg_soft_ratio", 0), "self_neg_conflict_ratio": wp.get("self_neg_conflict_ratio", 0),
            "other_positive_ratio": wp.get("other_positive_ratio", 0), "other_life_ratio": wp.get("other_life_ratio", 0),
            "other_deep_ratio": wp.get("other_deep_ratio", 0), "other_work_ratio": wp.get("other_work_ratio", 0),
            "other_neg_soft_ratio": wp.get("other_neg_soft_ratio", 0), "other_neg_conflict_ratio": wp.get("other_neg_conflict_ratio", 0),
            "emotion_counts": wp.get("emotion_counts", {}),
            "closeness": wp.get("closeness", 0),
            "closeness_rank": 0,
            "window": mode, "window_label": SCORE_WINDOWS[mode]["label"],
            "private_me": int(p_me), "private_other": int(p_other),
            "balance": wp.get("balance", 0),
            "last_ts": last_private_ts,
            "decay": mode,
            "last_private_ts": last_private_ts,
            "last_group_ts": last_group_ts,
            "last_group_name": wp.get("last_group_name", ""),
            "last_contact_ts": wp.get("last_contact_ts", 0),
            "last_contact_window_ts": wp.get("last_contact_window_ts", 0),
            "last_contact_source": source,
            "last_contact_group": wp.get("last_group_name", "") if source == "群聊" else "",
            "group_breakdown": wp.get("group_breakdown", []),
            "closeness_breakdown": wp.get("group_breakdown", []),
        }
        return out

    def get_person(self, pid: str, window: Any = DEFAULT_WINDOW, include_love: bool = False) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM persons WHERE id=?", (pid,)).fetchone()
        if not row:
            return None
        item = self._person_summary(row)
        item.update({
            "fields": _json_load(row["fields_json"], {}),
            "evidence": _json_load(row["evidence_json"], []),
            "source": row["source"] or "",
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "aliases": [dict(r) for r in self.conn.execute("SELECT id,alias,kind,group_id,first_seen,last_seen,count,note FROM aliases WHERE person_id=? ORDER BY id", (pid,))],
            "groups": [dict(r) for r in self.conn.execute("SELECT chat_id,group_name,msg_count,rank,group_nickname,role,first_seen,last_seen,note FROM person_groups WHERE person_id=? ORDER BY msg_count DESC, group_name", (pid,))],
        })
        groups_list = item.get("groups") or []
        mode = self._normalize_window(window)
        # 3.3.4 performance hotfix: never compute all 9538 people for a single profile.
        wp = self._window_profile_for_pid(pid, mode, offset=0) or {}
        cl = self._build_single_closeness(pid, mode, row, wp)
        eff = self._effective_polar_one(pid, row)
        lay = self.conn.execute("SELECT community,community_size,hub_ratio FROM person_layout WHERE person_id=?", (pid,)).fetchone()
        comm_labels = _json_load(self.meta("community_labels"), {})
        item.update({
            "private_score": cl.get("private_score", 0), "group_score": cl.get("group_score", 0),
            "group_me": cl.get("group_me", 0), "group_them": cl.get("group_them", 0),
            "group_reciprocity": cl.get("group_reciprocity", 0), "group_effective": cl.get("group_effective", 0),
            "total_interaction": cl.get("total_interaction", 0),
            "reciprocity": cl.get("reciprocity", 0), "effective_private": cl.get("effective_private", 0),
            "negative_effect": cl.get("negative_effect", 0),
            "historical_index": cl.get("historical_index", 0), "recent_index": cl.get("recent_index", 0),
            "continuity_factor": cl.get("continuity_factor", 1), "active_months": cl.get("active_months", 0),
            "closeness_multiplier": cl.get("closeness_multiplier", 0),
            "base_closeness": cl.get("base_closeness", 0),
            "recency_factor": cl.get("recency_factor", 1),
            "recency_effective": cl.get("recency_effective", cl.get("recency_factor", 1)),
            "inactive_days": cl.get("inactive_days"),
            "inactive_half_life": cl.get("inactive_half_life", INACTIVE_HALF_LIFE_DAYS),
            "emotion_factor": cl.get("emotion_factor", 1), "emotion_label": cl.get("emotion_label", "—"),
            "emotion_index": cl.get("emotion_index", 50), "emotion_self_index": cl.get("emotion_self_index", 50),
            "emotion_other_index": cl.get("emotion_other_index", 50),
            "negative_index": cl.get("negative_index", 0), "negative_self_index": cl.get("negative_self_index", 0),
            "negative_other_index": cl.get("negative_other_index", 0),
            "relation_index": cl.get("relation_index", 0), "interaction_index": cl.get("interaction_index", 0),
            "relation_me_to_them": cl.get("relation_me_to_them", 0), "relation_them_to_me": cl.get("relation_them_to_me", 0),
            "interaction_me_to_them": cl.get("interaction_me_to_them", 0), "interaction_them_to_me": cl.get("interaction_them_to_me", 0),
            "contact_index": cl.get("contact_index", 100),
            "emotion_self_factor": cl.get("emotion_self_factor", 1), "emotion_self_label": cl.get("emotion_self_label", "—"),
            "emotion_other_factor": cl.get("emotion_other_factor", 1), "emotion_other_label": cl.get("emotion_other_label", "—"),
            "positive_ratio": cl.get("positive_ratio", 0), "life_ratio": cl.get("life_ratio", 0),
            "deep_ratio": cl.get("deep_ratio", 0), "work_ratio": cl.get("work_ratio", 0),
            "neg_soft_ratio": cl.get("neg_soft_ratio", 0), "neg_conflict_ratio": cl.get("neg_conflict_ratio", 0),
            "self_positive_ratio": cl.get("self_positive_ratio", 0), "self_life_ratio": cl.get("self_life_ratio", 0),
            "self_deep_ratio": cl.get("self_deep_ratio", 0), "self_work_ratio": cl.get("self_work_ratio", 0),
            "self_neg_soft_ratio": cl.get("self_neg_soft_ratio", 0), "self_neg_conflict_ratio": cl.get("self_neg_conflict_ratio", 0),
            "other_positive_ratio": cl.get("other_positive_ratio", 0), "other_life_ratio": cl.get("other_life_ratio", 0),
            "other_deep_ratio": cl.get("other_deep_ratio", 0), "other_work_ratio": cl.get("other_work_ratio", 0),
            "other_neg_soft_ratio": cl.get("other_neg_soft_ratio", 0), "other_neg_conflict_ratio": cl.get("other_neg_conflict_ratio", 0),
            "emotion_counts": cl.get("emotion_counts", {}),
            "closeness": cl.get("closeness", 0), "closeness_rank": cl.get("closeness_rank", 0),
            "window": mode, "window_label": SCORE_WINDOWS[mode]["label"],
            "private_me": cl.get("private_me", 0), "private_other": cl.get("private_other", 0),
            "balance": cl.get("balance", 0), "last_ts": cl.get("last_ts", 0), "decay": mode,
            "last_private_ts": cl.get("last_private_ts", 0), "last_group_ts": cl.get("last_group_ts", 0),
            "last_group_name": cl.get("last_group_name", ""), "last_contact_ts": cl.get("last_contact_ts", 0),
            "last_contact_source": cl.get("last_contact_source", ""), "last_contact_group": cl.get("last_contact_group", ""),
            "community": (lay["community"] if lay else ""),
            "community_label": (comm_labels.get(str(lay["community"]), "") if lay else ""),
            "friend_edges": 1 if lay is not None else 0,
            "hub_ratio": (float(lay["hub_ratio"] or 0) if lay else 0.0),
            "closeness_breakdown": cl.get("group_breakdown", [])[:20],
            "effective_affiliation": eff.get("affiliation", item.get("affiliation")),
            "effective_affiliation_label": eff.get("affiliation_label", item.get("affiliation_label")),
            "effective_affiliation_domain": eff.get("affiliation_domain", item.get("affiliation_domain")),
            "effective_affiliation_color": eff.get("affiliation_color", item.get("affiliation_color")),
            "polar_class": eff.get("polar_class", item.get("affiliation_domain")),
            "layout_cluster": eff.get("layout_cluster", item.get("affiliation")),
        })
        # 3.3.3: window-local metrics override legacy closeness-derived values (reuse single wp).
        if wp:
            item["window_range"] = wp.get("range")
            item["window_days"] = wp.get("window_days")
            for k in (
                "has_data", "private_total", "private_me", "private_other", "group_me", "group_them",
                "group_effective", "effective_private", "effective_count", "effective_density",
                "effective_density_weekly", "effective_density_score", "total_interaction",
                "base_closeness", "reciprocity", "group_reciprocity", "balance", "contact_index",
                "continuity_index", "continuity_factor", "longest_gap_days", "active_days",
                "inactive_days", "affection_hits", "affection_score", "emotion_index",
                "negative_index", "negative_effect", "relation_index", "interaction_index",
                "closeness", "emotion_factor", "emotion_label", "emotion_self_index",
                "emotion_other_index", "emotion_self_factor", "emotion_self_label",
                "emotion_other_factor", "emotion_other_label", "negative_self_index",
                "negative_other_index", "positive_ratio", "life_ratio", "deep_ratio", "work_ratio",
                "neg_soft_ratio", "neg_conflict_ratio", "emotion_counts", "last_contact_ts",
            ):
                if k in wp:
                    item[k] = wp[k]
            item["private_score"] = int(wp.get("private_total") or 0)
            item["last_private_ts"] = int(wp.get("last_private_window_ts") or item.get("last_private_ts") or 0)
            item["last_group_ts"] = int(wp.get("last_group_window_ts") or 0)
            item["last_group_name"] = str(wp.get("last_group_name") or "")
            item["last_contact_window_ts"] = int(wp.get("last_contact_window_ts") or 0)
            item["last_contact_source"] = wp.get("last_contact_source", item.get("last_contact_source", ""))
            item["last_contact_group"] = wp.get("last_group_name", "") if wp.get("last_contact_source") == "群聊" else ""
            item["group_breakdown"] = wp.get("group_breakdown", [])
        try:
            from .people_ai import get_person_ai as _get_person_ai
            item["ai"] = _get_person_ai(self.path, pid)
        except Exception:
            item["ai"] = None
        try:
            item["trend"] = self._trend_all(pid, mode, cl)
        except Exception:
            item["trend"] = {"months": [], "summary": {}}
        try:
            item["window_stats"] = self._window_stats(pid, mode)
        except Exception:
            item["window_stats"] = None
        ws = item.get("window_stats") or {}
        self._apply_precision(pid, mode, item)
        basic = self._basic_message_stats(pid, mode)
        stats_obj = item.get("stats") or {}
        first_ts = int(stats_obj.get("first_ts") or 0)
        item["basic_stats"] = basic
        item["facts"] = {
            "window": mode, "window_label": SCORE_WINDOWS[mode]["label"],
            "last_contact_ts": int(cl.get("last_contact_ts") or cl.get("last_ts") or 0),
            "interactions": int(ws.get("total") or 0),
            "me": int(ws.get("me") or 0),
            "other": int(ws.get("other") or 0),
            "first_ts": first_ts,
            "group_count": len(groups_list),
            "top_hour": basic.get("top_hour"),
            "top_type": basic.get("top_type"),
        }
        gate = float(self.get_scoring_config().get("dimensions", {}).get("friend_gate", 60.0))
        assets_path = Path(str(getattr(getattr(self.cfg, "paths", None), "assets_db", "") or ""))
        want_love = bool(include_love) and assets_path.is_file()
        try:
            if want_love:
                ensure_love_profile(self.conn, assets_path, pid, friend_gate=gate)
            item["dimensions"] = get_dimension_profile(self.conn, pid, friend_gate=gate,
                                                       include_love=want_love, window=mode)
        except Exception:
            item["dimensions"] = {"period": None, "latest": None, "trend": [], "evidence": []}
        rels = self.conn.execute("SELECT * FROM relationships WHERE source_id=? OR target_id=? ORDER BY id", (pid, pid)).fetchall()
        rel_out = []
        for r in rels:
            other_id = r["target_id"] if r["source_id"] == pid else r["source_id"]
            other = self.conn.execute("SELECT name,display_name,short_name FROM persons WHERE id=?", (other_id,)).fetchone()
            rel_out.append({
                "id": r["id"], "source_id": r["source_id"], "target_id": r["target_id"],
                "other_id": other_id, "other_name": (other["display_name"] or other["name"]) if other else other_id,
                "kind": r["kind"], "kind_label": RELATION_KINDS.get(r["kind"], r["kind"]),
                "label": r["label"], "strength": r["strength"], "tier": r["tier"],
                "confirmed": bool(r["confirmed"]), "note": r["note"] or "",
                "evidence": _json_load(r["evidence_json"], []), "direction": "out" if r["source_id"] == pid else "in",
            })
        item["relationships"] = rel_out
        return item

    def _extract_group_events(self, conn: sqlite3.Connection) -> dict[str, Any]:
        """Phase 1: extract denoised group interactions from assets.db.

        Produces aggregated tables (no raw message text is stored):
          group_events         QUOTE / MENTION / CO_OCCUR per (group, src, dst)
          group_person_metrics burst-merged turns + explicit-interaction bonus
          group_person_monthly same, bucketed by month for decay modes
        """
        t0 = time.time()
        sel = self.conn.execute("SELECT id,wxid FROM persons WHERE is_self=1 ORDER BY id LIMIT 1").fetchone()
        self_pid = str(sel["id"]) if sel else "me"
        me_row = conn.execute("SELECT sender_username FROM messages WHERE is_sender=1 LIMIT 1").fetchone()
        me = str(me_row[0] if me_row else (sel["wxid"] if sel else "") or "")
        ident: dict[str, str] = {}
        for r in self.conn.execute("SELECT id,wxid,chat_id,is_self FROM persons"):
            pid = str(r["id"])
            for k in (r["wxid"], r["chat_id"]):
                if k:
                    ident[str(k)] = pid
        if me:
            ident[me] = self_pid

        def pid_of(uname: str) -> str | None:
            if not uname:
                return None
            u = uname.strip()
            if u == me:
                return self_pid
            return ident.get(u)

        members: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for r in conn.execute("SELECT chat_id,member_username,display_name FROM chat_members"):
            cid = str(r["chat_id"]); nm = _clean_str(r["display_name"], 60)
            if cid and nm:
                members[cid].append((str(r["member_username"] or ""), nm))
        contact_names: dict[str, str] = {}
        for r in conn.execute("SELECT username,remark,display_name,nick_name,alias FROM contacts"):
            u = str(r["username"] or "")
            nm = _clean_str(r["remark"] or r["display_name"] or r["nick_name"] or r["alias"] or "", 60)
            if u and nm:
                contact_names[u] = nm

        def name_map(cid: str) -> dict[str, set[str]]:
            d: dict[str, set[str]] = defaultdict(set)
            us = set()
            for u, n in members.get(cid, []):
                if u:
                    us.add(u)
                if n and len(n) <= 40:
                    d[n].add(u)
            for u in us:
                n = contact_names.get(u)
                if n and len(n) <= 40:
                    d[n].add(u)
            return d

        ref_re = re.compile(r"<refermsg>(.*?)</refermsg>", re.S)
        tag_res = {
            "chatusr": re.compile(r"<chatusr>(.*?)</chatusr>", re.S),
            "fromusr": re.compile(r"<fromusr>(.*?)</fromusr>", re.S),
        }
        at_re = re.compile(r"<atuserlist>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</atuserlist>", re.S)
        cdata_re = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
        wxid_re = re.compile(r"@(wxid_[A-Za-z0-9_\-]+)")
        skip_base = {10000, 10002}
        link_base = {48, 49}

        def parse_text_mentions(text: str, nm: Mapping[str, set[str]]) -> set[str]:
            out: set[str] = set()
            if not text or "@" not in text:
                return out
            for seg in text.split("@")[1:]:
                seg = seg.replace("\u2005", " ").replace("\xa0", " ").strip()
                if not seg or seg.startswith("所有人") or seg.lower().startswith("all"):
                    continue
                best = ""
                for name in nm:
                    if name and len(name) > len(best) and seg.startswith(name):
                        best = name
                if best:
                    us = nm[best]
                    if len(us) == 1:
                        out.update(us)
            for m in wxid_re.finditer(text):
                out.add(m.group(1))
            return out

        events: dict[tuple[str, str, str, str], list[Any]] = defaultdict(lambda: [0, 0.0, 0])
        pair_month: dict[tuple[str, str, str, str], list[Any]] = defaultdict(lambda: [0, 0.0, 0])
        pair_day: dict[tuple[str, str, str, str], list[Any]] = defaultdict(lambda: [0, 0.0, 0])
        dialog_window_sec = float(self.get_scoring_config()["group"].get("dialog_window_sec", 600))
        gpm_month: dict[tuple[str, str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        gpm_month_last: dict[tuple[str, str, str], int] = {}
        gpm_day: dict[tuple[str, str, str], list[float]] = defaultdict(lambda: [0.0, 0.0, 0])
        daily_cutoff = _now() - DAILY_RETENTION_DAYS * 86400
        gp_last: dict[tuple[str, str], int] = {}
        cnt = {"msgs": 0, "turns": 0, "quote": 0, "mention": 0, "cooc": 0, "quote_nouser": 0}

        def process_group(cid: str, gcount: int, first_ts: int, last_ts: int) -> None:
            span_days = max(1.0, ((last_ts or 0) - (first_ts or 0)) / 86400.0)
            window = 300 if (gcount or 0) / span_days > 300 else 600
            nm = name_map(cid)
            turns: list[tuple[str, int]] = []
            state: dict[str, Any] = {"pending": None, "targets": {}}
            last_cooc: dict[tuple[str, str], int] = {}
            last_turn: dict[str, int] = {}

            def record_pair(su: str, du: str, ts: int, ym: str, day: str, wt: float) -> None:
                if su == du or (su != me and du != me):
                    return
                acc = pair_month[(cid, su, du, ym)]
                acc[0] += 1; acc[1] += wt
                if ts > acc[2]:
                    acc[2] = ts
                if day:
                    acd = pair_day[(cid, su, du, day)]
                    acd[0] += 1; acd[1] += wt
                    if ts > acd[2]:
                        acd[2] = ts

            def flush_pending() -> None:
                pending = state["pending"]; targets = state["targets"]
                if not pending:
                    return
                src = pending["src"]; ts = pending["ts"]; w = pending["weight"]; ym = pending["ym"]
                day = time.strftime("%Y-%m-%d", time.localtime(ts)) if ts >= daily_cutoff else ""
                gpm_month[(cid, src, ym)][0] += w
                if ts > gpm_month_last.get((cid, src, ym), 0):
                    gpm_month_last[(cid, src, ym)] = ts
                if day:
                    gd = gpm_day[(cid, src, day)]
                    gd[0] += w
                    if ts > gd[2]:
                        gd[2] = ts
                prev_last = gp_last.get((cid, src), 0)
                if ts > prev_last:
                    gp_last[(cid, src)] = ts
                cnt["turns"] += 1
                for (s, d), (prio, wt) in targets.items():
                    if s == d:
                        continue
                    etype = "QUOTE" if prio == 3 else "MENTION"
                    ev = events[(cid, s, d, etype)]
                    ev[0] += 1; ev[1] += wt; ev[2] = max(ev[2], ts)
                    if etype == "QUOTE":
                        cnt["quote"] += 1
                        bonus_pair = ((d, 1.2), (s, 0.4))
                    else:
                        cnt["mention"] += 1
                        bonus_pair = ((d, 0.9), (s, 0.2))
                    for who, val in bonus_pair:
                        gpm_month[(cid, who, ym)][1] += val
                        if ts > gpm_month_last.get((cid, who, ym), 0):
                            gpm_month_last[(cid, who, ym)] = ts
                        if day:
                            gd = gpm_day[(cid, who, day)]
                            gd[1] += val
                            if ts > gd[2]:
                                gd[2] = ts
                        if ts > gp_last.get((cid, who), 0):
                            gp_last[(cid, who)] = ts
                if w >= 0.99:
                    seen: set[str] = set(); k = 0
                    for ps, pts in reversed(turns):
                        if k >= 3:
                            break
                        if ps == src or ps in seen:
                            continue
                        dt = ts - pts
                        if dt < 0:
                            continue
                        if dt > window:
                            break
                        seen.add(ps); k += 1
                        if (src, ps) in targets:
                            continue
                        pair = (src, ps) if src < ps else (ps, src)
                        if pair in last_cooc and ts - last_cooc[pair] < 1800:
                            continue
                        last_cooc[pair] = ts
                        cwt = math.exp(-dt / 300.0)
                        ev = events[(cid, src, ps, "CO_OCCUR")]
                        ev[0] += 1; ev[1] += cwt; ev[2] = max(ev[2], ts)
                        cnt["cooc"] += 1
                # Dialogue (for relationship/断联): both sides speak in the same
                # group within dialog_window_sec, or @/quote + reply within it.
                # Only turns between me and another member are recorded.
                if src == me and me:
                    for ou, ots in list(last_turn.items()):
                        if ou and ou != me and 0 <= ts - ots <= dialog_window_sec:
                            record_pair(me, ou, ts, ym, day, 1.0)
                elif me:
                    mt = last_turn.get(me, 0)
                    if mt and 0 <= ts - mt <= dialog_window_sec:
                        record_pair(src, me, ts, ym, day, 1.0)
                last_turn[src] = ts
                cutoff = ts - window
                while turns and turns[0][1] < cutoff:
                    turns.pop(0)
                turns.append((src, ts))
                state["pending"] = None
                state["targets"] = {}

            rows = conn.execute(
                "SELECT sender_username,create_time,is_sender,content,raw_content,local_type,base_type,appmsg_type "
                "FROM messages WHERE chat_id=? ORDER BY create_time, local_id", (cid,))
            for uname, ts_raw, is_sender, content, raw, local_type, base_type, appmsg_type in rows:
                cnt["msgs"] += 1
                if base_type in skip_base or local_type in skip_base:
                    continue
                src = me if is_sender else str(uname or "").strip()
                if not src or src.endswith("@chatroom") or src.startswith("gh_") or src.endswith("@openim"):
                    continue
                try:
                    ts = int(ts_raw or 0)
                except (TypeError, ValueError):
                    continue
                if not ts or appmsg_type == 2001:
                    continue
                txt = content if isinstance(content, str) else (content.decode("utf-8", "replace") if isinstance(content, bytes) else "")
                raw_s = raw if isinstance(raw, str) else (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else "")
                refm = ref_re.search(raw_s or "")
                is_link = (base_type in link_base) and not refm
                pending = state["pending"]
                if pending and (pending["src"] != src or ts - pending["last"] > 120):
                    flush_pending()
                    pending = state["pending"]
                if not pending:
                    pending = {"src": src, "ts": ts, "last": ts, "weight": 0.25 if is_link else 1.0,
                               "ym": time.strftime("%Y-%m", time.localtime(ts))}
                    state["pending"] = pending
                    state["targets"] = {}
                else:
                    pending["last"] = ts
                    if not is_link and pending["weight"] < 0.99:
                        pending["weight"] = 1.0
                targets = state["targets"]
                if refm:
                    body = refm.group(1)
                    dst = ""
                    for tag in ("chatusr", "fromusr"):
                        m = tag_res[tag].search(body)
                        if m:
                            dst = html.unescape(m.group(1) or "").strip()
                            if dst:
                                break
                    if not dst or dst.endswith("@chatroom"):
                        cnt["quote_nouser"] += 1
                    elif dst != src:
                        key = (src, dst); cur = targets.get(key)
                        if not cur or 3 > cur[0] or (3 == cur[0] and 1.6 > cur[1]):
                            targets[key] = (3, 1.6)
                if base_type == 1 or refm or base_type in (3, 47):
                    md = parse_text_mentions(txt, nm)
                    if raw_s and "atuserlist" in raw_s:
                        cleaned = ref_re.sub("", raw_s)
                        for am in at_re.finditer(cleaned):
                            val = cdata_re.search(am.group(1))
                            inner = val.group(1) if val else am.group(1)
                            for u in re.split(r"[,;\s]+", inner):
                                u = u.strip()
                                if u.startswith("wxid_") or u.endswith("@openim"):
                                    md.add(u)
                    md.discard(src); md.discard("")
                    k = len(md)
                    if k:
                        mw = 1.3 * (1.0 / math.sqrt(k) if k > 3 else 1.0)
                        for dst in md:
                            key = (src, dst); cur = targets.get(key)
                            if not cur or 2 > cur[0] or (2 == cur[0] and mw > cur[1]):
                                targets[key] = (2, mw)
            flush_pending()

        groups = conn.execute(
            "SELECT chat_id,msg_count,first_ts,last_ts FROM chats WHERE chat_id LIKE '%@chatroom'").fetchall()
        for grow in groups:
            process_group(str(grow["chat_id"]), int(grow["msg_count"] or 0),
                          int(grow["first_ts"] or 0), int(grow["last_ts"] or 0))

        ev_rows: list[tuple[Any, ...]] = []
        ev_pid: dict[tuple[str, str], list[Any]] = {}
        for (cid, su, du, etype), (n, w, last) in events.items():
            sp = pid_of(su); dp = pid_of(du)
            if not sp or not dp or sp == dp or not n:
                continue
            ev_rows.append((cid, sp, dp, etype, int(n), round(float(w), 4), int(last)))
            for p, is_src in ((sp, True), (dp, False)):
                acc = ev_pid.setdefault((cid, p), [0, 0, 0, 0, 0, 0.0, 0])
                if etype == "QUOTE":
                    acc[0 if is_src else 1] += int(n)
                elif etype == "MENTION":
                    acc[2 if is_src else 3] += int(n)
                else:
                    acc[4] += int(n)
                acc[5] += float(w)
                acc[6] = max(acc[6], int(last))

        gpm_acc: dict[tuple[str, str], list[float]] = {}
        monthly_rows: list[tuple[Any, ...]] = []
        for (cid, u, ym), (turns, bonus) in gpm_month.items():
            pid = pid_of(u)
            if not pid:
                continue
            monthly_rows.append((cid, pid, ym, round(turns, 4), round(bonus, 4),
                                 int(gpm_month_last.get((cid, u, ym), 0))))
            acc = gpm_acc.setdefault((cid, pid), [0.0, 0.0, 0.0])
            acc[0] += turns; acc[1] += bonus
        gpm_rows: list[tuple[Any, ...]] = []
        for (cid, pid), (turns, bonus, _x) in gpm_acc.items():
            ev = ev_pid.get((cid, pid), [0, 0, 0, 0, 0, 0.0, 0])
            last = max(int(gp_last.get((cid, pid), 0)), int(ev[6]))
            gpm_rows.append((cid, pid, round(turns, 4), round(bonus, 4), round(turns + bonus, 4),
                             int(ev[0]), int(ev[1]), int(ev[2]), int(ev[3]), int(ev[4]), last))

        daily_rows: list[tuple[Any, ...]] = []
        for (cid, u, day), (turns, bonus, last_ts) in gpm_day.items():
            pid = pid_of(u)
            if not pid:
                continue
            daily_rows.append((cid, pid, day, round(turns, 4), round(bonus, 4), int(last_ts)))
        pair_m_rows: list[tuple[Any, ...]] = []
        for (cid, su, du, ym), (n, w, last) in pair_month.items():
            sp = pid_of(su); dp = pid_of(du)
            if not sp or not dp or sp == dp:
                continue
            if sp != self_pid and dp != self_pid:
                continue
            pair_m_rows.append((cid, sp, dp, ym, int(n), round(float(w), 4), int(last)))
        pair_d_rows: list[tuple[Any, ...]] = []
        for (cid, su, du, day), (n, w, last) in pair_day.items():
            sp = pid_of(su); dp = pid_of(du)
            if not sp or not dp or sp == dp:
                continue
            if sp != self_pid and dp != self_pid:
                continue
            pair_d_rows.append((cid, sp, dp, day, int(n), round(float(w), 4), int(last)))
        self.conn.execute("DELETE FROM group_events")
        self.conn.execute("DELETE FROM group_pair_monthly")
        self.conn.execute("DELETE FROM group_pair_daily")
        self.conn.execute("DELETE FROM group_person_metrics")
        self.conn.execute("DELETE FROM group_person_monthly")
        self.conn.execute("DELETE FROM group_person_daily")
        if ev_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO group_events(chat_id,src,dst,event_type,events,weight,last_ts) VALUES(?,?,?,?,?,?,?)",
                ev_rows)
        if pair_m_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO group_pair_monthly(chat_id,src,dst,ym,events,weight,last_ts) VALUES(?,?,?,?,?,?,?)",
                pair_m_rows)
        if pair_d_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO group_pair_daily(chat_id,src,dst,day,events,weight,last_ts) VALUES(?,?,?,?,?,?,?)",
                pair_d_rows)
        if gpm_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO group_person_metrics(chat_id,person_id,turns,bonus,effective,quote_sent,quote_recv,"
                "mention_sent,mention_recv,cooc,last_ts) VALUES(?,?,?,?,?,?,?,?,?,?,?)", gpm_rows)
        if monthly_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO group_person_monthly(chat_id,person_id,ym,turns,bonus,last_ts) VALUES(?,?,?,?,?,?)",
                monthly_rows)
        if daily_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO group_person_daily(chat_id,person_id,day,turns,bonus,last_ts) VALUES(?,?,?,?,?,?)",
                daily_rows)
        res = {"events": len(ev_rows), "persons": len(gpm_rows), "monthly": len(monthly_rows),
               "pair_monthly": len(pair_m_rows), "pair_daily": len(pair_d_rows),
               "groups": len(groups), "counts": cnt, "seconds": round(time.time() - t0, 2)}
        self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('group_events_at',?)",
                          (json.dumps(res, ensure_ascii=False),))
        self.conn.commit()
        return res

    def _rebuild_affinity_and_layout(self) -> dict[str, Any]:
        """Phase 2/3: precompute weighted person affinity + Louvain communities."""
        t0 = time.time()
        now = _now()
        sel_self = self.conn.execute("SELECT id FROM persons WHERE is_self=1 ORDER BY id LIMIT 1").fetchone()
        self_pid = str(sel_self["id"]) if sel_self else None
        pg_by_group: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for r in self.conn.execute("SELECT person_id,chat_id,msg_count FROM person_groups"):
            pid = str(r["person_id"])
            if pid == self_pid:
                continue
            pg_by_group[str(r["chat_id"])].append((pid, int(r["msg_count"] or 0)))
        pairs: dict[tuple[str, str], list[Any]] = {}
        for _cid, members in pg_by_group.items():
            if len(members) < 2:
                continue
            if len(members) > 40:
                members = sorted(members, key=lambda x: (-x[1], x[0]))[:40]
            for i in range(len(members)):
                a, ca = members[i]
                for j in range(i + 1, len(members)):
                    b, cb = members[j]
                    if a == b:
                        continue
                    key = (a, b) if a < b else (b, a)
                    w = 1.0 + 0.25 * math.log1p(min(ca, cb))
                    acc = pairs.get(key)
                    if acc is None:
                        pairs[key] = [w, 1, 0.0, 0, 0, 0, 0]
                    else:
                        acc[0] += w; acc[1] += 1
        for r in self.conn.execute("SELECT src,dst,event_type,events,weight,last_ts FROM group_events"):
            a, b = sorted((str(r["src"]), str(r["dst"])))
            if a == b or a == self_pid or b == self_pid:
                continue
            acc = pairs.setdefault((a, b), [0.0, 0, 0.0, 0, 0, 0, 0])
            et = str(r["event_type"]); n = int(r["events"] or 0); ew = float(r["weight"] or 0.0)
            acc[2] += ew
            acc[0] += ew * {"QUOTE": 0.6, "MENTION": 0.45, "CO_OCCUR": 0.15}.get(et, 0.2)
            if et == "QUOTE":
                acc[3] += n
            elif et == "MENTION":
                acc[4] += n
            else:
                acc[5] += n
            acc[6] = max(int(acc[6]), int(r["last_ts"] or 0))
        if len(pairs) > 450000:
            keep = sorted(pairs.items(), key=lambda kv: -kv[1][0])[:450000]
            pairs = dict(keep)

        # Louvain first-level local moving on the weighted undirected affinity graph.
        adj: dict[str, dict[str, float]] = defaultdict(dict)
        for (a, b), acc in pairs.items():
            w = float(acc[0] or 0.0)
            if w <= 0:
                continue
            adj[a][b] = adj[a].get(b, 0.0) + w
            adj[b][a] = adj[b].get(a, 0.0) + w
        nodes = sorted(adj)
        deg = {u: sum(adj[u].values()) for u in nodes}
        m2 = sum(deg.values()) or 1.0
        comm = {u: u for u in nodes}
        tot = {u: deg[u] for u in nodes}
        order = sorted(nodes, key=lambda u: (-deg[u], u))
        iterations = 0
        for _it in range(8):
            iterations += 1
            moved = 0
            for u in order:
                cu = comm[u]; du = deg[u]
                tot[cu] -= du
                nw: dict[str, float] = {}
                for v, w in adj[u].items():
                    cv = comm[v]
                    nw[cv] = nw.get(cv, 0.0) + w
                best = cu
                best_gain = nw.get(cu, 0.0) - tot.get(cu, 0.0) * du / m2
                for c, w in nw.items():
                    if c == cu:
                        continue
                    gain = w - tot.get(c, 0.0) * du / m2
                    if gain > best_gain + 1e-12 or (abs(gain - best_gain) <= 1e-12 and c < best):
                        best_gain = gain; best = c
                tot[best] = tot.get(best, 0.0) + du
                if best != cu:
                    comm[u] = best; moved += 1
            if not moved:
                break
        groups: dict[str, list[str]] = defaultdict(list)
        for u in nodes:
            groups[comm[u]].append(u)
        ordered = sorted(groups.values(), key=lambda xs: (-len(xs), xs[0]))
        cid_of: dict[str, str] = {}
        csize: dict[str, int] = {}
        for idx, members in enumerate(ordered, 1):
            if len(members) < 3:
                continue
            cid = f"c{idx:03d}"
            csize[cid] = len(members)
            for u in members:
                cid_of[u] = cid
        # Hub ratio = share of incident affinity weight that crosses the Louvain communities.
        total_w: dict[str, float] = defaultdict(float)
        cross_w: dict[str, float] = defaultdict(float)
        for (a, b), acc in pairs.items():
            w = float(acc[0] or 0.0)
            if w <= 0:
                continue
            total_w[a] += w; total_w[b] += w
            if cid_of.get(a) != cid_of.get(b):
                cross_w[a] += w; cross_w[b] += w

        aff_rows = [(a, b, round(float(acc[0]), 4), int(acc[1]), round(float(acc[2]), 4), int(acc[3]),
                     int(acc[4]), int(acc[5]), int(acc[6])) for (a, b), acc in pairs.items()]
        lay_rows = []
        for u in nodes:
            ratio = (cross_w.get(u, 0.0) / total_w[u]) if total_w.get(u, 0) > 0 and cid_of.get(u) else 0.0
            lay_rows.append((u, cid_of.get(u, ""), csize.get(cid_of.get(u, ""), 0), round(ratio, 4), now))
        self.conn.execute("DELETE FROM person_affinity")
        self.conn.execute("DELETE FROM person_layout")
        if aff_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO person_affinity(a,b,weight,groups,events,quote,mention,cooc,last_ts) VALUES(?,?,?,?,?,?,?,?,?)",
                aff_rows)
        if lay_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO person_layout(person_id,community,community_size,hub_ratio,updated_at) VALUES(?,?,?,?,?)",
                lay_rows)
        # Human-readable labels for Louvain communities: their most populated shared group.
        gn = {str(r["chat_id"]): _clean_str(r["group_name"], 60)
              for r in self.conn.execute("SELECT chat_id, MAX(group_name) group_name FROM person_groups GROUP BY chat_id")}
        comm_groups: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for cid, members in pg_by_group.items():
            for pid, _cnt in members:
                c = cid_of.get(pid)
                if c:
                    comm_groups[c][cid] += 1
        comm_labels: dict[str, str] = {}
        for cid_key in csize:
            groups4 = comm_groups.get(cid_key) or {}
            if not groups4:
                continue
            top_cid = max(groups4.items(), key=lambda kv: (kv[1], kv[0]))[0]
            nm = gn.get(top_cid) or ""
            if nm and not nm.endswith("@chatroom") and not nm.isdigit():
                comm_labels[cid_key] = nm
        self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('community_labels',?)",
                          (json.dumps(comm_labels, ensure_ascii=False),))
        res = {"pairs": len(aff_rows), "nodes": len(nodes), "communities": len(csize),
               "largest": max(csize.values()) if csize else 0, "iterations": iterations,
               "seconds": round(time.time() - t0, 2)}
        self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('affinity_at',?)",
                          (json.dumps(res, ensure_ascii=False),))
        self.conn.commit()
        return res

    def _basic_message_stats(self, pid: str, mode: str) -> dict[str, Any]:
        """Lightweight top-hour / top-type facts for the collapsible basic stats.

        3.3.4 hotfix: sample up to the latest 12,000 messages in the selected window
        (instead of GROUP BY scanning every message of a huge single chat) so the
        person detail stays fast; small chats are exact.
        """
        row = self.conn.execute("SELECT chat_id FROM persons WHERE id=?", (pid,)).fetchone()
        chat_id = str(row["chat_id"] or "") if row else ""
        if not chat_id:
            return {}
        conn = self._assets_conn()
        if conn is None:
            return {}
        try:
            spec = SCORE_WINDOWS.get(mode) or SCORE_WINDOWS[DEFAULT_WINDOW]
            cutoff = 0
            if spec.get("unit") == "day":
                cutoff = _now() - int(spec.get("days") or 30) * 86400
            elif spec.get("unit") == "month":
                cutoff = _now() - int(spec.get("months") or 12) * 31 * 86400
            where = "chat_id=?" + (" AND create_time>=?" if cutoff else "")
            args = (chat_id, cutoff) if cutoff else (chat_id,)
            sample = conn.execute(
                "SELECT CAST(strftime('%H',create_time,'unixepoch','localtime') AS INTEGER) h, base_type "
                "FROM messages WHERE " + where + " ORDER BY create_time DESC LIMIT 12000", args).fetchall()
            if not sample:
                return {"top_hour": None, "top_type": None, "top_type_key": None}
            hour_counts: dict[int, int] = {}
            type_counts: dict[int, int] = {}
            for r in sample:
                h = r[0]
                if h is not None:
                    hour_counts[int(h)] = hour_counts.get(int(h), 0) + 1
                bt = int(r[1] or 0)
                type_counts[bt] = type_counts.get(bt, 0) + 1
            top_hour = max(hour_counts.items(), key=lambda kv: (kv[1], -kv[0]))[0] if hour_counts else None
            bt = max(type_counts.items(), key=lambda kv: (kv[1], -kv[0]))[0] if type_counts else 0
            labels = {1: "文本", 3: "图片", 34: "语音", 43: "视频", 47: "表情", 49: "链接/文件"}
            return {
                "top_hour": int(top_hour) if top_hour is not None else None,
                "top_type": labels.get(bt, "其他" if bt else None),
                "top_type_key": bt or None,
                "sampled": len(sample),
            }
        except sqlite3.Error:
            return {}
        finally:
            conn.close()

    def _message_quality_profile(self, pid: str, mode: str) -> dict[str, float]:
        """Sample up to 400 recent messages in this window to estimate noise/burst."""
        row = self.conn.execute("SELECT chat_id FROM persons WHERE id=?", (pid,)).fetchone()
        chat_id = str(row["chat_id"] or "") if row else ""
        if not chat_id:
            return {"noise_ratio": 0.0, "burst_ratio": 0.0}
        conn = self._assets_conn()
        if conn is None:
            return {"noise_ratio": 0.0, "burst_ratio": 0.0}
        try:
            spec = SCORE_WINDOWS.get(mode) or SCORE_WINDOWS[DEFAULT_WINDOW]
            cutoff = 0
            if spec.get("unit") == "day":
                cutoff = _now() - int(spec.get("days") or 30) * 86400
            elif spec.get("unit") == "month":
                cutoff = _now() - int(spec.get("months") or 12) * 31 * 86400
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(messages)")}
            if "content" not in cols:
                return {"noise_ratio": 0.0, "burst_ratio": 0.0}
            base_sel = "base_type" if "base_type" in cols else "1 AS base_type"
            where = "chat_id=?" + (" AND create_time>=?" if cutoff else "")
            args = (chat_id, cutoff) if cutoff else (chat_id,)
            rows = conn.execute(
                "SELECT content," + base_sel + " FROM messages WHERE " + where +
                " ORDER BY create_time DESC LIMIT 400", args).fetchall()
        except sqlite3.Error:
            return {"noise_ratio": 0.0, "burst_ratio": 0.0}
        finally:
            conn.close()
        n = len(rows)
        if n <= 0:
            return {"noise_ratio": 0.0, "burst_ratio": 0.0}
        noise = 0
        counts: dict[str, int] = {}
        for r in rows:
            raw = r["content"]
            bt = int(r["base_type"] or 1) if "base_type" in r.keys() else 1
            if metrics_precision.is_noise_message(raw, bt):
                noise += 1
            txt = metrics_precision._text(raw)
            if txt:
                counts[txt[:40]] = counts.get(txt[:40], 0) + 1
        # Repeated identical lines in a burst are weaker evidence than varied dialogue.
        duplicate_extra = sum(max(0, c - 1) for c in counts.values())
        burst_ratio = min(0.8, duplicate_extra / float(n))
        return {"noise_ratio": min(0.8, noise / float(n)), "burst_ratio": burst_ratio}

    def _apply_precision(self, pid: str, mode: str, item: dict[str, Any]) -> None:
        """Calibrate displayed window-local indices and compute equal-length previous-window deltas."""
        stats = item.get("stats") or {}
        ws = item.get("window_stats") or {}
        total = int(ws.get("total") or 0)
        active_days = ws.get("active_days")
        if active_days is None:
            active_days = stats.get("active_days")
        try:
            active_days = int(active_days or 0)
        except (TypeError, ValueError):
            active_days = 0
        if total > 0 and active_days <= 0:
            active_days = max(1, min(30, total // 5))
        profile = self._message_quality_profile(pid, mode)
        raw_metrics = {
            "relation_index": item.get("relation_index"),
            "interaction_index": item.get("interaction_index"),
            "emotion_index": item.get("emotion_index"),
            "negative_index": item.get("negative_index"),
        }
        cal = metrics_precision.calibrate_metrics(
            raw_metrics, total=total, active_days=active_days,
            noise_ratio=profile["noise_ratio"], burst_ratio=profile["burst_ratio"])
        cal["raw"] = raw_metrics
        item["precision"] = cal
        for k in ("relation_index", "interaction_index", "emotion_index", "negative_index"):
            if cal.get(k) is not None:
                item[k] = cal[k]

        # Period comparison = equal-length immediately preceding window.
        # "all" deliberately has no previous-window comparison (delta = None).
        current = {
            "relation": item.get("relation_index") if total > 0 else None,
            "interaction": item.get("interaction_index") if total > 0 else None,
            "emotion": item.get("emotion_index") if total > 0 else None,
        }
        cur_rng = self._window_range_for(mode, offset=0, pid=pid)
        changes: dict[str, Any] = {
            "basis": "none" if mode == "all" else "previous_equal_window",
            "delta_unit": "index_points",
            "current_start": cur_rng.get("start_day") if cur_rng else None,
            "current_end": cur_rng.get("end_day") if cur_rng else None,
            "previous_start": None, "previous_end": None,
            "relation_current": current["relation"],
            "relation_prev": None, "relation_delta": None,
            "interaction_current": current["interaction"],
            "interaction_prev": None, "interaction_delta": None,
            "emotion_current": current["emotion"],
            "emotion_prev": None, "emotion_delta": None,
        }
        if mode != "all" and total > 0:
            prev_rng = self._window_range_for(mode, offset=1, pid=pid) or {}
            changes["previous_start"] = prev_rng.get("start_day")
            changes["previous_end"] = prev_rng.get("end_day")
            prev_wp = self._window_profile_for_pid(pid, mode, offset=1)
            if prev_wp and prev_wp.get("has_data"):
                prev_total = int(round(float(prev_wp.get("private_total") or 0.0)
                                       + float(prev_wp.get("group_me") or 0.0)
                                       + float(prev_wp.get("group_them") or 0.0)))
                prev_active = int(prev_wp.get("active_days") or 0)
                prev_cal = metrics_precision.calibrate_metrics(
                    {"relation_index": prev_wp.get("relation_index"),
                     "interaction_index": prev_wp.get("interaction_index"),
                     "emotion_index": prev_wp.get("emotion_index"),
                     "negative_index": prev_wp.get("negative_index")},
                    total=max(1, prev_total), active_days=prev_active,
                    noise_ratio=profile["noise_ratio"], burst_ratio=profile["burst_ratio"])
                changes["relation_prev"] = prev_cal.get("relation_index")
                changes["interaction_prev"] = prev_cal.get("interaction_index")
                changes["emotion_prev"] = prev_cal.get("emotion_index")
                changes["relation_delta"] = metrics_precision.safe_delta(current["relation"], changes["relation_prev"])
                changes["interaction_delta"] = metrics_precision.safe_delta(current["interaction"], changes["interaction_prev"])
                changes["emotion_delta"] = metrics_precision.safe_delta(current["emotion"], changes["emotion_prev"])
        item["changes"] = changes

        # Keep trend summary aligned with the exact same current/changes basis.
        trend = item.get("trend")
        if isinstance(trend, dict):
            try:
                rows = [r for r in (trend.get("months") or []) if isinstance(r, dict) and r.get("has_data")]
                summary = trend.setdefault("summary", {})
                summary["current"] = current["relation"]
                summary["delta"] = changes.get("relation_delta")
                summary["relation_index"] = current["relation"]
                summary["interaction_index"] = current["interaction"]
                summary["emotion_index"] = current["emotion"]
                summary["high"] = max((float(r.get("relation_index") or 0.0) for r in rows), default=None)
                summary["low"] = min((float(r.get("relation_index") or 0.0) for r in rows), default=None)
                summary["points"] = len(rows)
            except Exception:
                pass

    def _activity_map(self) -> dict[str, dict[str, int]]:
        """Per-person last-any/last-me/last-other timestamps derived from assets.db.

        Cached in the local people DB keyed by the assets DB signature; default
        sorts never invoke this expensive scan. The scan uses the covering
        messages_activity_idx index and is serialized per people DB so startup
        prewarm and a first recent_me/recent_other request never duplicate work."""
        apath = Path(getattr(self.cfg.paths, "assets_db", ""))
        if not apath.is_file():
            return {}
        sig = ""
        try:
            st = apath.stat()
            sig = f"{apath}:{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            sig = ""
        stored = self.meta("person_activity_sig")
        if sig and stored == sig:
            rows = self.conn.execute("SELECT person_id,last_any_ts,last_me_ts,last_other_ts,total FROM person_activity").fetchall()
            if rows:
                return {str(r["person_id"]): {"last_any_ts": int(r["last_any_ts"] or 0),
                                              "last_me_ts": int(r["last_me_ts"] or 0),
                                              "last_other_ts": int(r["last_other_ts"] or 0),
                                              "total": int(r["total"] or 0)} for r in rows}
        lock = _activity_lock_for(self.path)
        with lock:
            # Double-check after waiting for the background prewarm/build.
            stored = self.meta("person_activity_sig")
            if sig and stored == sig:
                rows = self.conn.execute("SELECT person_id,last_any_ts,last_me_ts,last_other_ts,total FROM person_activity").fetchall()
                if rows:
                    return {str(r["person_id"]): {"last_any_ts": int(r["last_any_ts"] or 0),
                                                  "last_me_ts": int(r["last_me_ts"] or 0),
                                                  "last_other_ts": int(r["last_other_ts"] or 0),
                                                  "total": int(r["total"] or 0)} for r in rows}
            try:
                from .db import ensure_people_activity_index
                ensure_people_activity_index(apath)
            except Exception:
                pass
            assets = self._assets_conn()
            if assets is None:
                return {}
            try:
                agg = {}
                for r in assets.execute(
                    "SELECT chat_id, MAX(create_time) last_any, "
                    "MAX(CASE WHEN is_sender=1 THEN create_time END) last_me, "
                    "MAX(CASE WHEN is_sender=0 THEN create_time END) last_other, COUNT(*) total "
                    "FROM messages WHERE chat_id IS NOT NULL AND chat_id != '' GROUP BY chat_id"
                ):
                    agg[str(r["chat_id"])] = (int(r["last_any"] or 0), int(r["last_me"] or 0),
                                              int(r["last_other"] or 0), int(r["total"] or 0))
            except sqlite3.Error:
                return {}
            finally:
                assets.close()
            out: dict[str, dict[str, int]] = {}
            now = _now()
            rows_to_save = []
            for r in self.conn.execute("SELECT id,chat_id FROM persons"):
                cid = str(r["chat_id"] or "")
                vals = agg.get(cid)
                if not vals:
                    continue
                pid = str(r["id"])
                out[pid] = {"last_any_ts": vals[0], "last_me_ts": vals[1], "last_other_ts": vals[2], "total": vals[3]}
                rows_to_save.append((pid, vals[0], vals[1], vals[2], vals[3], now))
            if rows_to_save:
                self.conn.executemany(
                    "INSERT INTO person_activity(person_id,last_any_ts,last_me_ts,last_other_ts,total,updated_at) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(person_id) DO UPDATE SET last_any_ts=excluded.last_any_ts,"
                    "last_me_ts=excluded.last_me_ts,last_other_ts=excluded.last_other_ts,total=excluded.total,updated_at=excluded.updated_at",
                    rows_to_save)
                if sig:
                    self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                                      ("person_activity_sig", json.dumps(sig, ensure_ascii=False)))
                self.conn.commit()
            return out

    def _window_density_all(self, mode: str) -> tuple[dict[str, float], float]:
        """Window message counts per person divided by the window length in months."""
        ckey = (str(self.path), _people_cache_sig(self.path), "density", mode)
        hit = _people_cache_get(ckey)
        if hit is not None:
            return hit
        spec = SCORE_WINDOWS[mode]
        now_ts = _now()
        now_ym = time.strftime("%Y-%m", time.localtime(now_ts))
        today = time.strftime("%Y-%m-%d", time.localtime(now_ts))
        totals: dict[str, int] = {}
        if spec["unit"] == "day":
            days = int(spec.get("days") or 30)
            start_day = time.strftime("%Y-%m-%d", time.localtime(now_ts - (days - 1) * 86400))
            for r in self.conn.execute(
                "SELECT person_id,SUM(total) total FROM private_daily WHERE day>=? AND day<=? GROUP BY person_id",
                (start_day, today)):
                totals[str(r["person_id"])] = int(r["total"] or 0)
            length = max(1.0, days / 30.0)
        elif spec["unit"] == "all":
            firsts: dict[str, str] = {}
            lasts: dict[str, str] = {}
            for r in self.conn.execute(
                "SELECT person_id,SUM(total) total,MIN(CASE WHEN total>0 THEN ym END) first,MAX(CASE WHEN total>0 THEN ym END) last "
                "FROM private_monthly GROUP BY person_id"):
                pid = str(r["person_id"])
                totals[pid] = int(r["total"] or 0)
                firsts[pid] = str(r["first"] or "")
                lasts[pid] = str(r["last"] or "")
            out_all: dict[str, float] = {}
            for pid, total in totals.items():
                months = 1
                try:
                    f, l = firsts.get(pid, ""), lasts.get(pid, "")
                    if f and l:
                        fy, fm = int(f[:4]), int(f[5:7]); ly, lm = int(l[:4]), int(l[5:7])
                        months = max(1, (ly - fy) * 12 + (lm - fm) + 1)
                except Exception:
                    months = 1
                out_all[pid] = total / float(months)
            res = (out_all, 1.0)
            _people_cache_put(ckey, res)
            return res
        else:
            months = int(spec.get("months") or 12)
            keys = self._month_keys_ending(now_ym, months)
            qs = ",".join("?" for _ in keys)
            for r in self.conn.execute(
                "SELECT person_id,SUM(total) total FROM private_monthly WHERE ym IN (" + qs + ") GROUP BY person_id",
                keys):
                totals[str(r["person_id"])] = int(r["total"] or 0)
            length = max(1.0, float(months))
        out = {pid: total / length for pid, total in totals.items()}
        res = (out, length)
        _people_cache_put(ckey, res)
        return res

    def _self_pid(self) -> str | None:
        row = self.conn.execute("SELECT id FROM persons WHERE is_self=1 ORDER BY id LIMIT 1").fetchone()
        return str(row["id"]) if row else None

    def _group_pen_map(self) -> dict[str, float]:
        gamma = float(self.get_scoring_config()["group"]["size_gamma"])
        gm = {str(r["chat_id"]): int(r["member_count"] or 0)
              for r in self.conn.execute("SELECT chat_id,member_count FROM group_metrics")}
        fb = {str(r["chat_id"]): int(r["c"] or 0) + 1
              for r in self.conn.execute("SELECT chat_id,COUNT(DISTINCT person_id) c FROM person_groups GROUP BY chat_id")}
        out: dict[str, float] = {}
        for cid in set(gm) | set(fb):
            n = gm.get(cid) or fb.get(cid) or 0
            out[cid] = (1.0 / (math.log1p(n) ** gamma)) if n > 1 else 0.0
        return out

    def _window_range_for(self, mode: str, offset: int = 0, now_ts: int | None = None,
                          pid: str | None = None) -> dict[str, Any] | None:
        spec = SCORE_WINDOWS.get(mode) or SCORE_WINDOWS[DEFAULT_WINDOW]
        now_ts = int(now_ts or _now())
        unit = spec["unit"]
        today_d = date.fromtimestamp(now_ts)
        now_ym = today_d.strftime("%Y-%m")
        if unit == "all":
            if offset > 0:
                return None
            start_day = today_d.isoformat()
            if pid:
                r = self.conn.execute(
                    "SELECT MIN(ym) a FROM private_monthly WHERE person_id=? AND total>0", (pid,)).fetchone()
                if r and r["a"]:
                    start_day = str(r["a"])[:7] + "-01"
                else:
                    r2 = self.conn.execute(
                        "SELECT MIN(day) a FROM private_daily WHERE person_id=? AND total>0", (pid,)).fetchone()
                    if r2 and r2["a"]:
                        start_day = str(r2["a"])
            return {"kind": "month", "start_day": start_day, "end_day": today_d.isoformat(),
                    "months": None, "window_days": _day_span_days(start_day, today_d.isoformat()), "offset": offset}
        if unit == "day":
            days = int(spec.get("days") or 30)
            end_d = today_d - timedelta(days=offset * days)
            start_d = end_d - timedelta(days=days - 1)
            return {"kind": "day", "start_day": start_d.isoformat(), "end_day": end_d.isoformat(),
                    "months": [start_d.strftime("%Y-%m"), end_d.strftime("%Y-%m")],
                    "window_days": days, "offset": offset}
        months_n = int(spec.get("months") or 12)
        if offset:
            base_end = _shift_ym(now_ym, -offset * months_n)
            months = self._month_keys_ending(base_end, months_n)
            end_day = _month_last_day(months[-1])
        else:
            months = self._month_keys_ending(now_ym, months_n)
            end_day = today_d.isoformat()
        start_day = months[0] + "-01"
        return {"kind": "month", "start_day": start_day, "end_day": end_day,
                "months": months, "window_days": _day_span_days(start_day, end_day), "offset": offset}

    def _fetch_window_components(self, pid: str, rng: Mapping[str, Any], now_ts: int | None = None) -> dict[str, Any]:
        start_day, end_day = str(rng["start_day"]), str(rng["end_day"])
        months = rng.get("months")
        self_pid = self._self_pid()
        white = self.conn.execute("SELECT chat_id FROM persons WHERE id=?", (pid,)).fetchone()
        chat_id = str(white["chat_id"] or "") if white else ""
        aw = float(self.get_scoring_config()["group"]["activity_weight"])
        pens = self._group_pen_map()
        emo_cols = self._emo_cols_sql().split(",")
        emo_agg_cols = [c for c in emo_cols if c != "person_id"]
        p_tot = 0.0; p_me = 0.0; last_private = 0
        active_days: set[str] = set()
        emo_acc = {c: 0 for c in emo_agg_cols}
        aff_hits = 0.0
        if rng["kind"] == "day":
            rows = self.conn.execute(
                "SELECT day,total,me,last_ts FROM private_daily WHERE person_id=? AND day>=? AND day<=?",
                (pid, start_day, end_day)).fetchall()
            for r in rows:
                p_tot += float(r["total"] or 0); p_me += float(r["me"] or 0)
                last_private = max(last_private, int(r["last_ts"] or 0))
                if int(r["total"] or 0) > 0:
                    active_days.add(str(r["day"]))
            try:
                for r in self.conn.execute(
                    "SELECT " + ",".join(emo_agg_cols) + " FROM person_emotion_daily "
                    "WHERE person_id=? AND day>=? AND day<=?", (pid, start_day, end_day)):
                    for c in emo_agg_cols:
                        emo_acc[c] += int(r[c] or 0)
            except sqlite3.Error:
                pass
            try:
                ar = self.conn.execute(
                    "SELECT COALESCE(SUM(hits),0) h FROM person_affection_daily WHERE person_id=? AND day>=? AND day<=?",
                    (pid, start_day, end_day)).fetchone()
                aff_hits = float(ar["h"] or 0) if ar else 0.0
            except sqlite3.Error:
                aff_hits = 0.0
            pair_rows = self.conn.execute(
                "SELECT chat_id,src,dst,SUM(weight) w,MAX(last_ts) last_ts FROM group_pair_daily "
                "WHERE day>=? AND day<=? AND ((src=? AND dst=?) OR (src=? AND dst=?)) GROUP BY chat_id,src,dst",
                (start_day, end_day, self_pid or "", pid, pid, self_pid or "")).fetchall() if self_pid else []
        else:
            if months is None:
                rows = self.conn.execute(
                    "SELECT ym,total,me,last_ts FROM private_monthly WHERE person_id=?", (pid,)).fetchall()
            else:
                qs = ",".join("?" for _ in months)
                rows = self.conn.execute(
                    "SELECT ym,total,me,last_ts FROM private_monthly WHERE person_id=? AND ym IN (" + qs + ")",
                    [pid] + list(months)).fetchall() if months else []
            for r in rows:
                p_tot += float(r["total"] or 0); p_me += float(r["me"] or 0)
                last_private = max(last_private, int(r["last_ts"] or 0))
            try:
                if months is None:
                    erows = self.conn.execute(
                        "SELECT " + ",".join(emo_agg_cols) + " FROM person_emotion_monthly WHERE person_id=?", (pid,)).fetchall()
                else:
                    qs = ",".join("?" for _ in months)
                    erows = self.conn.execute(
                        "SELECT " + ",".join(emo_agg_cols) + " FROM person_emotion_monthly WHERE person_id=? AND ym IN (" + qs + ")",
                        [pid] + list(months)).fetchall() if months else []
                for r in erows:
                    for c in emo_agg_cols:
                        emo_acc[c] += int(r[c] or 0)
            except sqlite3.Error:
                pass
            try:
                if months is None:
                    ar = self.conn.execute(
                        "SELECT COALESCE(SUM(hits),0) h FROM person_affection_monthly WHERE person_id=?", (pid,)).fetchone()
                else:
                    qs = ",".join("?" for _ in months)
                    ar = self.conn.execute(
                        "SELECT COALESCE(SUM(hits),0) h FROM person_affection_monthly WHERE person_id=? AND ym IN (" + qs + ")",
                        [pid] + list(months)).fetchone() if months else None
                aff_hits = float(ar["h"] or 0) if ar else 0.0
            except sqlite3.Error:
                aff_hits = 0.0
            # Active days from retained daily buckets whenever covered.
            try:
                for r in self.conn.execute(
                    "SELECT day FROM private_daily WHERE person_id=? AND day>=? AND day<=? AND total>0",
                    (pid, start_day, end_day)):
                    active_days.add(str(r["day"]))
            except sqlite3.Error:
                pass
            if months is None:
                pair_rows = self.conn.execute(
                    "SELECT chat_id,src,dst,SUM(weight) w,MAX(last_ts) last_ts FROM group_pair_monthly "
                    "WHERE ((src=? AND dst=?) OR (src=? AND dst=?)) GROUP BY chat_id,src,dst",
                    (self_pid or "", pid, pid, self_pid or "")).fetchall() if self_pid else []
            else:
                qs = ",".join("?" for _ in months)
                pair_rows = self.conn.execute(
                    "SELECT chat_id,src,dst,SUM(weight) w,MAX(last_ts) last_ts FROM group_pair_monthly "
                    "WHERE ym IN (" + qs + ") AND ((src=? AND dst=?) OR (src=? AND dst=?)) GROUP BY chat_id,src,dst",
                    list(months) + [self_pid or "", pid, pid, self_pid or ""]).fetchall() if (self_pid and months) else []
        g_me = 0.0; g_them = 0.0; g_last = 0
        per_group: dict[str, list[float]] = {}
        for r in pair_rows:
            cid = str(r["chat_id"])
            pen = pens.get(cid, 0.0)
            if pen <= 0:
                continue
            w_raw = float(r["w"] or 0)
            w = w_raw * aw * pen
            rec = per_group.setdefault(cid, [0.0, 0.0, 0])
            if self_pid and str(r["src"]) == self_pid:
                g_me += w
                rec[0] += w
            elif self_pid and str(r["dst"]) == self_pid:
                g_them += w
                rec[1] += w
            g_last = max(g_last, int(r["last_ts"] or 0))
            rec[2] = max(rec[2], int(r["last_ts"] or 0))
        last_group_ts = g_last
        last_group_name = ""
        group_breakdown: list[dict[str, Any]] = []
        if per_group:
            cids = list(per_group.keys())
            qs_g = ",".join("?" for _ in cids)
            try:
                ginfo = {str(r["chat_id"]): (str(r["name"] or ""), int(r["member_count"] or 0))
                         for r in self.conn.execute(
                             "SELECT chat_id,name,member_count FROM group_metrics WHERE chat_id IN (" + qs_g + ")",
                             cids)}
            except sqlite3.Error:
                ginfo = {}
            best_last = -1
            for cid, rec in per_group.items():
                nm, n = ginfo.get(cid, (cid, 0))
                contrib = rec[0] + rec[1]
                if contrib > 0:
                    group_breakdown.append({
                        "chat_id": cid, "name": nm or cid, "member_count": n,
                        "my_effective": round(rec[0], 3), "their_effective": round(rec[1], 3),
                        "contribution": round(contrib, 3),
                    })
                if rec[2] > best_last:
                    best_last = rec[2]; last_group_name = nm or cid
            group_breakdown.sort(key=lambda x: (-x["contribution"], x["name"]))
        # All-time last contact for display (separate from window inactive_days).
        last_all = last_private
        try:
            r = self.conn.execute(
                "SELECT MAX(last_ts) m FROM private_monthly WHERE person_id=?", (pid,)).fetchone()
            if r and r["m"]:
                last_all = max(last_all, int(r["m"]))
        except sqlite3.Error:
            pass
        return {
            "private_total": p_tot, "private_me": p_me,
            "g_me": g_me, "g_them": g_them,
            "emo_counts": {c: int(emo_acc.get(c, 0)) for c in emo_agg_cols},
            "affection_hits": aff_hits,
            "active_days": active_days,
            "last_contact_window": max(last_private, g_last),
            "last_contact_all": last_all,
            "last_private_window": last_private,
            "last_group_window": last_group_ts,
            "last_group_name": last_group_name,
            "group_breakdown": group_breakdown,
        }

    def _window_profile_for_pid(self, pid: str, mode: str, offset: int = 0,
                                now_ts: int | None = None) -> dict[str, Any] | None:
        now_ts = int(now_ts or _now())
        rng = self._window_range_for(mode, offset=offset, now_ts=now_ts, pid=pid)
        if rng is None:
            return None
        comp = self._fetch_window_components(pid, rng, now_ts)
        as_of = now_ts if offset == 0 else self._day_end_ts(rng["end_day"])
        prof = _compose_window_profile(
            private_total=comp["private_total"], private_me=comp["private_me"],
            g_me=comp["g_me"], g_them=comp["g_them"], emo_counts=comp["emo_counts"],
            affection_hits=comp["affection_hits"], active_days=comp["active_days"],
            start_day=rng["start_day"], end_day=rng["end_day"], as_of_ts=as_of,
            last_contact_ts=comp["last_contact_window"], cfg=self.get_scoring_config(),
        )
        prof["range"] = rng
        prof["last_contact_ts"] = max(int(comp["last_contact_window"] or 0), int(comp["last_contact_all"] or 0))
        prof["last_contact_window_ts"] = int(comp["last_contact_window"] or 0)
        prof["last_private_window_ts"] = int(comp.get("last_private_window") or 0)
        prof["last_group_window_ts"] = int(comp.get("last_group_window") or 0)
        prof["last_group_name"] = str(comp.get("last_group_name") or "")
        prof["group_breakdown"] = comp.get("group_breakdown") or []
        prev_t = int(prof["last_group_window_ts"]); priv_t = int(prof["last_private_window_ts"])
        prof["last_contact_source"] = "群聊" if prev_t > priv_t else ("私聊" if priv_t > 0 else "")
        return prof

    def _trend_segments(self, mode: str, now_ts: int, pid: str | None = None) -> list[dict[str, Any]]:
        today_d = date.fromtimestamp(now_ts)
        now_ym = today_d.strftime("%Y-%m")
        ttype, tcount = SCORE_WINDOWS[mode]["trend"]
        segs: list[dict[str, Any]] = []
        if ttype == "day":
            n = int(tcount or 30)
            for i in range(n):
                d = today_d - timedelta(days=n - 1 - i)
                ds = d.isoformat()
                segs.append({"key": ds, "period": ds, "ym": ds[:7], "label": f"{d.month}/{d.day}",
                             "unit": "day", "start_day": ds, "end_day": ds,
                             "months": [ds[:7]], "kind": "day"})
        elif ttype == "week":
            n = int(tcount or 13)
            for i in range(n):
                end_d = today_d - timedelta(days=(n - 1 - i) * 7)
                start_d = end_d - timedelta(days=6)
                segs.append({"key": start_d.isoformat(), "period": start_d.isoformat(),
                             "ym": start_d.strftime("%Y-%m"), "label": f"{start_d.month}/{start_d.day}",
                             "unit": "week", "start_day": start_d.isoformat(), "end_day": end_d.isoformat(),
                             "months": sorted({start_d.strftime("%Y-%m"), end_d.strftime("%Y-%m")}),
                             "kind": "day"})
        elif ttype == "month":
            n = int(tcount or 12)
            for ym in self._month_keys_ending(now_ym, n):
                y, m = int(ym[:4]), int(ym[5:7])
                start_day = ym + "-01"
                end_day = _month_last_day(ym)
                if ym == now_ym:
                    end_day = min(end_day, today_d.isoformat())
                segs.append({"key": ym, "period": ym, "ym": ym,
                             "label": f"{str(y)[2:]}年{m}月", "unit": "month",
                             "start_day": start_day, "end_day": end_day,
                             "months": [ym], "kind": "month"})
        elif ttype == "quarter":
            n = int(tcount or 8)
            cur_q = today_d.year * 4 + (today_d.month - 1) // 3
            for qi in range(cur_q - n + 1, cur_q + 1):
                y, q0 = qi // 4, qi % 4
                q = q0 + 1
                months = [f"{y:04d}-{m:02d}" for m in range(q0 * 3 + 1, q0 * 3 + 4)]
                start_day = months[0] + "-01"
                end_day = _month_last_day(months[-1])
                if y == today_d.year and q == (today_d.month - 1) // 3 + 1:
                    end_day = min(end_day, today_d.isoformat())
                segs.append({"key": f"{y:04d}-Q{q}", "period": f"{y:04d}-Q{q}", "ym": now_ym if y == today_d.year and q == (today_d.month - 1)//3 + 1 else months[-1],
                             "label": f"{y} Q{q}", "unit": "quarter",
                             "start_day": start_day, "end_day": end_day,
                             "months": months, "kind": "month"})
        else:  # year_all
            row = self.conn.execute(
                "SELECT MIN(ym) a FROM private_monthly WHERE person_id=? AND total>0", (pid,)).fetchone() if pid else None
            first_year = int(str(row["a"])[:4]) if row and row["a"] else today_d.year
            cur_year = today_d.year
            for y in range(first_year, cur_year + 1):
                months = [f"{y:04d}-{m:02d}" for m in range(1, 13)]
                start_day = f"{y:04d}-01-01"
                end_day = f"{y:04d}-12-31"
                if y == cur_year:
                    end_day = min(end_day, today_d.isoformat())
                segs.append({"key": str(y), "period": str(y), "ym": now_ym if y == cur_year else f"{y:04d}-12",
                             "label": str(y), "unit": "year", "start_day": start_day, "end_day": end_day,
                             "months": months, "kind": "month"})
        return segs



    def _window_stats(self, pid: str, mode: str) -> dict[str, Any]:
        spec = SCORE_WINDOWS[mode]
        now_ts = _now()
        if spec["unit"] == "day":
            days = int(spec.get("days") or 30)
            start_day = time.strftime("%Y-%m-%d", time.localtime(now_ts - (days - 1) * 86400))
            today = time.strftime("%Y-%m-%d", time.localtime(now_ts))
            r = self.conn.execute(
                "SELECT COALESCE(SUM(total),0) total,COALESCE(SUM(me),0) me,"
                "MIN(CASE WHEN total>0 THEN day END) first,MAX(CASE WHEN total>0 THEN day END) last,"
                "SUM(CASE WHEN total>0 THEN 1 ELSE 0 END) active FROM private_daily "
                "WHERE person_id=? AND day>=? AND day<=?", (pid, start_day, today)).fetchone()
            total = int(r["total"] or 0); me = int(r["me"] or 0)
            return {"unit": "day", "total": total, "me": me, "other": max(0, total - me),
                    "first": r["first"] or "", "last": r["last"] or "",
                    "active_days": int(r["active"] or 0), "active_months": None}
        now_ym = time.strftime("%Y-%m", time.localtime(now_ts))
        if spec["unit"] == "all":
            r = self.conn.execute(
                "SELECT COALESCE(SUM(total),0) total,COALESCE(SUM(me),0) me,"
                "MIN(CASE WHEN total>0 THEN ym END) first,MAX(CASE WHEN total>0 THEN ym END) last,"
                "SUM(CASE WHEN total>0 THEN 1 ELSE 0 END) active FROM private_monthly WHERE person_id=?",
                (pid,)).fetchone()
        else:
            months = self._month_keys_ending(now_ym, int(spec.get("months") or 12))
            qs = ",".join("?" for _ in months)
            r = self.conn.execute(
                "SELECT COALESCE(SUM(total),0) total,COALESCE(SUM(me),0) me,"
                "MIN(CASE WHEN total>0 THEN ym END) first,MAX(CASE WHEN total>0 THEN ym END) last,"
                "SUM(CASE WHEN total>0 THEN 1 ELSE 0 END) active FROM private_monthly "
                "WHERE person_id=? AND ym IN (" + qs + ")", [pid] + months).fetchone()
        total = int(r["total"] or 0); me = int(r["me"] or 0)
        return {"unit": "month", "total": total, "me": me, "other": max(0, total - me),
                "first": r["first"] or "", "last": r["last"] or "",
                "active_days": None, "active_months": int(r["active"] or 0)}

    @staticmethod
    def _normalize_window(window: Any) -> str:
        w = str(window or "").strip().lower()
        if w in LEGACY_WINDOW_MAP:
            w = LEGACY_WINDOW_MAP[w]
        return w if w in SCORE_WINDOWS else DEFAULT_WINDOW

    @staticmethod
    def _month_keys_ending(end_ym: str, count: int) -> list[str]:
        try:
            y = int(end_ym[:4]); m = int(end_ym[5:7])
        except Exception:
            y = int(time.strftime("%Y", time.localtime())); m = int(time.strftime("%m", time.localtime()))
        out = []
        for _ in range(max(1, int(count))):
            out.append(f"{y:04d}-{m:02d}")
            m -= 1
            if m <= 0:
                m = 12; y -= 1
        return list(reversed(out))

    @staticmethod
    def _month_bounds_ts(ym: str) -> tuple[int, int]:
        y = int(ym[:4]); m = int(ym[5:7])
        start = int(time.mktime((y, m, 1, 0, 0, 0, 0, 0, -1)))
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        end = int(time.mktime((ny, nm, 1, 0, 0, 0, 0, 0, -1))) - 1
        return start, end

    @staticmethod
    def _day_start_ts(day: str) -> int:
        y, m, d = int(day[:4]), int(day[5:7]), int(day[8:10])
        return int(time.mktime((y, m, d, 0, 0, 0, 0, 0, -1)))

    @classmethod
    def _day_end_ts(cls, day: str) -> int:
        return cls._day_start_ts(day) + 86399

    @staticmethod
    def _emo_cols_sql() -> str:
        return ("person_id,total,positive,life,deep,work,neg_soft,neg_conflict,"
                "me_total,me_positive,me_life,me_deep,me_work,me_neg_soft,me_neg_conflict")

    @staticmethod
    def _emo_dict_from_row(r: Mapping[str, Any]) -> dict[str, int]:
        return {"total": int(r["total"] or 0), "positive": int(r["positive"] or 0),
                "life": int(r["life"] or 0), "deep": int(r["deep"] or 0), "work": int(r["work"] or 0),
                "neg_soft": int(r["neg_soft"] or 0), "neg_conflict": int(r["neg_conflict"] or 0),
                "me_total": int(r["me_total"] or 0), "me_positive": int(r["me_positive"] or 0),
                "me_life": int(r["me_life"] or 0), "me_deep": int(r["me_deep"] or 0),
                "me_work": int(r["me_work"] or 0), "me_neg_soft": int(r["me_neg_soft"] or 0),
                "me_neg_conflict": int(r["me_neg_conflict"] or 0)}

    def _closeness_all(self, window: Any = DEFAULT_WINDOW) -> dict[str, dict[str, Any]]:
        """Single-flight, mode-keyed cache wrapper (stable DB fingerprint)."""
        mode = self._normalize_window(window)
        ckey = (str(self.path), _people_cache_sig(self.path), "closeness", mode)
        hit = _people_cache_get(ckey)
        if hit is not None:
            return hit
        lock = _closeness_lock_for((str(self.path), mode))
        with lock:
            ckey = (str(self.path), _people_cache_sig(self.path), "closeness", mode)
            hit = _people_cache_get(ckey)
            if hit is not None:
                return hit
            return self._closeness_all_impl(mode)

    def _closeness_all_impl(self, window: Any = DEFAULT_WINDOW) -> dict[str, dict[str, Any]]:
        cfg = self.get_scoring_config()
        gcfg = cfg["group"]; rcfg = cfg["reciprocity"]; recfg = cfg["recency"]
        mode = self._normalize_window(window)
        ckey = (str(self.path), _people_cache_sig(self.path), "closeness", mode)
        hit = _people_cache_get(ckey)
        if hit is not None:
            return hit
        spec = SCORE_WINDOWS[mode]
        unit = spec["unit"]
        now_ts = _now()
        now_ym = time.strftime("%Y-%m", time.localtime(now_ts))
        today = time.strftime("%Y-%m-%d", time.localtime(now_ts))
        sel = self.conn.execute("SELECT id FROM persons WHERE is_self=1 ORDER BY id LIMIT 1").fetchone()
        self_pid = str(sel["id"]) if sel else None

        gm = {str(r["chat_id"]): {"name": r["name"] or "", "member_count": int(r["member_count"] or 0)}
              for r in self.conn.execute("SELECT chat_id,name,member_count FROM group_metrics")}
        fallback_members = {str(r["chat_id"]): int(r["c"] or 0)
                            for r in self.conn.execute("SELECT chat_id, COUNT(DISTINCT person_id) c FROM person_groups GROUP BY chat_id")}
        by_person_groups: dict[str, list[str]] = defaultdict(list)
        for r in self.conn.execute("SELECT person_id,chat_id FROM person_groups"):
            by_person_groups[str(r["person_id"])].append(str(r["chat_id"]))

        priv: dict[str, list[float]] = {}
        g_by_group: dict[str, dict[str, dict[str, float]]] = defaultdict(dict)
        emo_by_pid: dict[str, dict[str, int]] = {}
        if unit == "day":
            days = int(spec.get("days") or 30)
            start_day = time.strftime("%Y-%m-%d", time.localtime(now_ts - (days - 1) * 86400))
            for r in self.conn.execute(
                "SELECT person_id,SUM(total) total,SUM(me) me,MAX(last_ts) last_ts FROM private_daily "
                "WHERE day>=? AND day<=? GROUP BY person_id", (start_day, today)
            ):
                priv[str(r["person_id"])] = [float(r["total"] or 0), float(r["me"] or 0), float(r["last_ts"] or 0)]
            for r in self.conn.execute(
                "SELECT chat_id,person_id,SUM(turns+bonus) eff,MAX(last_ts) last_ts FROM group_person_daily "
                "WHERE day>=? AND day<=? GROUP BY chat_id,person_id", (start_day, today)
            ):
                g_by_group[str(r["chat_id"])][str(r["person_id"])] = {
                    "effective": float(r["eff"] or 0), "last_ts": int(r["last_ts"] or 0)}
            cols = self._emo_cols_sql()
            emo_agg = ",".join(f"SUM({c}) {c}" for c in cols.split(",") if c != "person_id")
            for r in self.conn.execute(
                f"SELECT person_id,{emo_agg} FROM person_emotion_daily WHERE day>=? AND day<=? GROUP BY person_id",
                (start_day, today)
            ):
                emo_by_pid[str(r["person_id"])] = self._emo_dict_from_row(r)
        else:
            where = ""
            params: list[Any] = []
            if unit != "all":
                months = self._month_keys_ending(now_ym, int(spec.get("months") or 12))
                where = " WHERE ym IN (" + ",".join("?" for _ in months) + ")"
                params = months
            for r in self.conn.execute(
                "SELECT person_id,SUM(total) total,SUM(me) me,MAX(last_ts) last_ts FROM private_monthly" + where + " GROUP BY person_id",
                params
            ):
                priv[str(r["person_id"])] = [float(r["total"] or 0), float(r["me"] or 0), float(r["last_ts"] or 0)]
            for r in self.conn.execute(
                "SELECT chat_id,person_id,SUM(turns+bonus) eff,MAX(last_ts) last_ts FROM group_person_monthly" + where + " GROUP BY chat_id,person_id",
                params
            ):
                g_by_group[str(r["chat_id"])][str(r["person_id"])] = {
                    "effective": float(r["eff"] or 0), "last_ts": int(r["last_ts"] or 0)}
            cols = self._emo_cols_sql()
            emo_agg = ",".join(f"SUM({c}) {c}" for c in cols.split(",") if c != "person_id")
            for r in self.conn.execute(
                f"SELECT person_id,{emo_agg} FROM person_emotion_monthly" + where + " GROUP BY person_id",
                params
            ):
                emo_by_pid[str(r["person_id"])] = self._emo_dict_from_row(r)

        active_months_by_pid: dict[str, set[str]] = defaultdict(set)
        recent_cl: dict[str, dict[str, Any]] = {}
        if mode == "all":
            for r in self.conn.execute("SELECT person_id, ym FROM private_monthly WHERE total>0"):
                active_months_by_pid[str(r["person_id"])].add(str(r["ym"]))
            if self_pid:
                for r in self.conn.execute(
                    "SELECT CASE WHEN src=? THEN dst ELSE src END other, ym FROM group_pair_monthly "
                    "WHERE (src=? OR dst=?) AND weight>0", (self_pid, self_pid, self_pid)
                ):
                    active_months_by_pid[str(r["other"])].add(str(r["ym"]))
            if mode == "all":
                try:
                    recent_cl = self._closeness_all("12m")
                except Exception:
                    recent_cl = {}
        # Directed pair interactions between "me" and each person, per shared group,
        # split into me->TA (out) and TA->me (in) for the selected window.
        pair_dir: dict[tuple[str, str, str], dict[str, float]] = {}
        if self_pid:
            if unit == "day":
                days = int(spec.get("days") or 30)
                start_day = time.strftime("%Y-%m-%d", time.localtime(now_ts - (days - 1) * 86400))
                pair_rows = self.conn.execute(
                    "SELECT chat_id,src,dst,SUM(weight) w,MAX(last_ts) last_ts FROM group_pair_daily "
                    "WHERE day>=? AND day<=? AND (src=? OR dst=?) GROUP BY chat_id,src,dst",
                    (start_day, today, self_pid, self_pid)
                ).fetchall()
            else:
                if unit == "all":
                    pair_rows = self.conn.execute(
                        "SELECT chat_id,src,dst,SUM(weight) w,MAX(last_ts) last_ts FROM group_pair_monthly "
                        "WHERE (src=? OR dst=?) GROUP BY chat_id,src,dst", (self_pid, self_pid)
                    ).fetchall()
                else:
                    months = self._month_keys_ending(now_ym, int(spec.get("months") or 12))
                    qs = ",".join("?" for _ in months)
                    pair_rows = self.conn.execute(
                        f"SELECT chat_id,src,dst,SUM(weight) w,MAX(last_ts) last_ts FROM group_pair_monthly "
                        f"WHERE ym IN ({qs}) AND (src=? OR dst=?) GROUP BY chat_id,src,dst",
                        list(months) + [self_pid, self_pid]
                    ).fetchall()
            for r in pair_rows:
                pair_dir[(str(r["chat_id"]), str(r["src"]), str(r["dst"]))] = {
                    "weight": float(r["w"] or 0), "last_ts": int(r["last_ts"] or 0)}

        p_info: dict[str, dict[str, float]] = {}
        for pid, v in priv.items():
            tot = v[0]; me_v = v[1]
            p_info[pid] = {"total": tot, "me": me_v, "other": max(0.0, tot - me_v), "last_ts": int(v[2])}
        people = self.conn.execute("SELECT id,is_self FROM persons").fetchall()
        self_ids = {str(r["id"]) for r in people if int(r["is_self"] or 0)}
        activity_weight = float(gcfg["activity_weight"])
        gamma = float(gcfg["size_gamma"])
        g_base = float(rcfg["group_base"]); g_slope = float(rcfg["group_slope"])
        p_base = float(rcfg["private_base"]); p_slope = float(rcfg["private_slope"])
        half_life = float(recfg["half_life_days"])
        cont_k = float(cfg.get("continuity", {}).get("months_k", 6.0))
        spec_label = spec["label"]

        out: dict[str, dict[str, Any]] = {}
        # V5: the loop below runs for every person; pure helpers are memoised per call
        # so identical zero-emotion / repeated ratio combinations are computed once.
        emo_cache: dict[tuple, dict[str, Any]] = {}
        rel_cache: dict[tuple, int] = {}
        ci_cache: dict[float, int] = {}
        _EMO_KEYS = ("total", "positive", "life", "deep", "work", "neg_soft", "neg_conflict",
                     "me_total", "me_positive", "me_life", "me_deep", "me_work", "me_neg_soft",
                     "me_neg_conflict", "other_total", "other_positive", "other_life", "other_deep",
                     "other_work", "other_neg_soft", "other_neg_conflict")

        def _emo_cached(raw: Mapping[str, Any] | None) -> dict[str, Any]:
            key = tuple(int((raw or {}).get(k) or 0) for k in _EMO_KEYS) if raw else ()
            hit = emo_cache.get(key)
            if hit is None:
                hit = _emotion_metrics(raw, cfg)
                emo_cache[key] = hit
            return hit

        def _ci_cached(val: float) -> int:
            hit = ci_cache.get(val)
            if hit is None:
                hit = _closeness_index(val, cfg)
                ci_cache[val] = hit
            return hit

        def _rel_cached(inter: int, emo_i: int, rec: float, neg: int) -> int:
            key = (inter, emo_i, float(rec), int(neg))
            hit = rel_cache.get(key)
            if hit is None:
                hit = _relation_index_from_parts(inter, emo_i, rec, neg, cfg)
                rel_cache[key] = hit
            return hit

        for row in people:
            pid = str(row["id"])
            pv = p_info.get(pid) or {"total": 0.0, "me": 0.0, "other": 0.0, "last_ts": 0}
            private = float(pv["total"]); p_me = float(pv["me"]); p_other = float(pv["other"])
            g_me_sum = 0.0; g_them_sum = 0.0
            last_group_ts = 0; last_group_name = ""
            breakdown: list[dict[str, Any]] = []
            for cid in by_person_groups.get(pid, []):
                info = gm.get(cid) or {}
                n = int(info.get("member_count") or 0)
                if n <= 1:
                    n = int(fallback_members.get(cid) or 0) + 1
                if n <= 1:
                    continue
                penalty = 1.0 / (math.log1p(n) ** gamma)
                pout = pair_dir.get((cid, self_pid or "", pid)) or {}
                pin = pair_dir.get((cid, pid, self_pid or "")) or {}
                w_me = float(pout.get("weight") or 0)
                w_them = float(pin.get("weight") or 0)
                c_me = activity_weight * w_me * penalty
                c_them = activity_weight * w_them * penalty
                contrib = c_me + c_them
                g_me_sum += c_me; g_them_sum += c_them
                # Recency/断联 only counts real two-way group dialogue turns.
                for ts_k in (int(pout.get("last_ts") or 0), int(pin.get("last_ts") or 0)):
                    if ts_k > last_group_ts:
                        last_group_ts = ts_k; last_group_name = info.get("name") or cid
                if contrib > 0:
                    breakdown.append({
                        "chat_id": cid, "name": info.get("name") or cid, "member_count": n,
                        "my_effective": round(w_me, 3), "their_effective": round(w_them, 3),
                        "my_weight": round(w_me, 3), "their_weight": round(w_them, 3),
                        "my_contribution": round(c_me, 3), "their_contribution": round(c_them, 3),
                        "contribution": round(contrib, 3),
                    })
            breakdown.sort(key=lambda x: (-x["contribution"], x["name"]))
            g_raw = g_me_sum + g_them_sum
            g_reciprocity = (2.0 * min(g_me_sum, g_them_sum) / g_raw) if g_raw > 0 else 0.0
            g_eff = (g_raw * (g_base + g_slope * g_reciprocity)) if g_raw > 0 else 0.0
            gs = round(g_eff, 3)
            reciprocity = (2.0 * min(p_me, p_other) / private) if private > 0 else 0.0
            p_eff = (private * (p_base + p_slope * reciprocity)) if private > 0 else 0.0
            total_interaction = p_eff + g_eff
            base_closeness = round(total_interaction, 3)
            multiplier = round(total_interaction / p_eff, 4) if p_eff > 0 else 0.0

            last_private_ts = int(pv.get("last_ts") or 0)
            last_contact_ts = max(last_private_ts, last_group_ts)
            if last_contact_ts > 0:
                inactive_days = max(0, int((now_ts - last_contact_ts) / 86400))
                recency_factor = round(0.5 ** (inactive_days / half_life), 6)
            else:
                inactive_days = None
                recency_factor = 0.0
            last_contact_source = "" if last_contact_ts <= 0 else ("群聊" if last_group_ts > last_private_ts else "私聊")
            emo = _emo_cached(emo_by_pid.get(pid))
            emotion_factor = float(emo["emotion_factor"])
            # "全部" combines historical sediment (with continuity) and recent 12m activity.
            recency_effective = 1.0 if mode == "all" else recency_factor
            closeness = round(base_closeness * recency_effective * emotion_factor, 3)
            interaction_index = _ci_cached(base_closeness)
            neg_effect = max(int(emo["negative_index"]), int(emo["negative_self_index"]), int(emo["negative_other_index"]))
            relation_hist = _rel_cached(interaction_index, int(emo["emotion_index"]), recency_effective, neg_effect)
            dir_me_inter = _ci_cached(p_me + g_me_sum)
            dir_them_inter = _ci_cached(p_other + g_them_sum)
            hist_me_to_them = _rel_cached(dir_me_inter, int(emo["emotion_self_index"]), recency_effective, int(emo["negative_self_index"]))
            hist_them_to_me = _rel_cached(dir_them_inter, int(emo["emotion_other_index"]), recency_effective, int(emo["negative_other_index"]))
            active_months = len(active_months_by_pid.get(pid, ()))
            continuity_factor = 1.0
            if mode == "all":
                k_cont = cont_k
                continuity_factor = (active_months / (active_months + k_cont)) if (k_cont > 0 and active_months > 0) else (1.0 if k_cont <= 0 else 0.0)
            historical_index = int(round(relation_hist * continuity_factor))
            recent_index = int((recent_cl.get(pid) or {}).get("relation_index", 0)) if mode == "all" else 0
            hist_dir_me = int(round(hist_me_to_them * continuity_factor))
            hist_dir_them = int(round(hist_them_to_me * continuity_factor))
            if mode == "all":
                recent_row = recent_cl.get(pid) or {}
                recent_dir_me = int(recent_row.get("relation_me_to_them", 0))
                recent_dir_them = int(recent_row.get("relation_them_to_me", 0))
                relation_index = max(historical_index, recent_index)
                relation_me_to_them = max(hist_dir_me, recent_dir_me)
                relation_them_to_me = max(hist_dir_them, recent_dir_them)
            else:
                relation_index = relation_hist
                relation_me_to_them = hist_me_to_them
                relation_them_to_me = hist_them_to_me
            contact_index = max(0, min(100, int(round(recency_factor * 100))))
            balance = round(2.0 * min(p_me, p_other) / (p_me + p_other), 4) if (p_me + p_other) > 0 else 0.0
            emo_counts = emo["emotion_counts"]
            out[pid] = {
                "window": mode, "window_label": spec_label,
                "historical_index": historical_index, "recent_index": recent_index,
                "continuity_factor": round(continuity_factor, 4), "active_months": active_months,
                "private_score": int(private) if private > 0 else 0, "group_score": gs,
                "group_me": round(g_me_sum, 3), "group_them": round(g_them_sum, 3),
                "group_reciprocity": round(g_reciprocity, 4), "group_effective": round(g_eff, 3),
                "closeness_multiplier": multiplier, "base_closeness": base_closeness,
                "total_interaction": round(total_interaction, 3),
                "reciprocity": round(reciprocity, 4), "effective_private": round(p_eff, 3),
                "recency_factor": recency_factor, "recency_effective": recency_effective, "inactive_days": inactive_days,
                "inactive_half_life": half_life,
                "emotion_factor": emotion_factor, "emotion_label": emo["emotion_label"],
                "emotion_self_factor": emo["emotion_self_factor"], "emotion_self_label": emo["emotion_self_label"],
                "emotion_other_factor": emo["emotion_other_factor"], "emotion_other_label": emo["emotion_other_label"],
                "positive_ratio": emo["positive_ratio"], "life_ratio": emo["life_ratio"],
                "deep_ratio": emo["deep_ratio"], "work_ratio": emo["work_ratio"],
                "neg_soft_ratio": emo["neg_soft_ratio"], "neg_conflict_ratio": emo["neg_conflict_ratio"],
                "self_positive_ratio": emo["self_positive_ratio"], "self_life_ratio": emo["self_life_ratio"],
                "self_deep_ratio": emo["self_deep_ratio"], "self_work_ratio": emo["self_work_ratio"],
                "self_neg_soft_ratio": emo["self_neg_soft_ratio"], "self_neg_conflict_ratio": emo["self_neg_conflict_ratio"],
                "other_positive_ratio": emo["other_positive_ratio"], "other_life_ratio": emo["other_life_ratio"],
                "other_deep_ratio": emo["other_deep_ratio"], "other_work_ratio": emo["other_work_ratio"],
                "other_neg_soft_ratio": emo["other_neg_soft_ratio"], "other_neg_conflict_ratio": emo["other_neg_conflict_ratio"],
                "emotion_counts": emo_counts,
                "relation_index": relation_index, "interaction_index": interaction_index,
                "relation_me_to_them": relation_me_to_them, "relation_them_to_me": relation_them_to_me,
                "interaction_me_to_them": dir_me_inter, "interaction_them_to_me": dir_them_inter,
                "contact_index": contact_index, "emotion_index": emo["emotion_index"],
                "emotion_self_index": emo["emotion_self_index"], "emotion_other_index": emo["emotion_other_index"],
                "negative_index": emo["negative_index"], "negative_self_index": emo["negative_self_index"],
                "negative_other_index": emo["negative_other_index"], "negative_effect": neg_effect,
                "closeness": closeness,
                "private_me": int(p_me), "private_other": int(p_other),
                "balance": balance, "last_ts": last_private_ts,
                "last_private_ts": last_private_ts, "last_group_ts": last_group_ts, "last_group_name": last_group_name,
                "last_contact_ts": last_contact_ts, "last_contact_source": last_contact_source,
                "last_contact_group": last_group_name if last_contact_source == "群聊" else "",
                "decay": mode, "group_breakdown": breakdown,
            }
        # 3.3.3: window-local metrics for list sorting, computed in one batch pass
        # (no per-person SQL; safe for 9k+ people, still background/prewarm-friendly).
        rng = self._window_range_for(mode, 0, pid=None) or {}
        start_day = str(rng.get("start_day") or today)
        end_day = str(rng.get("end_day") or today)
        if mode == "all":
            try:
                rmin = self.conn.execute("SELECT MIN(day) a FROM private_daily WHERE total>0").fetchone()
                if rmin and rmin["a"]:
                    start_day = str(rmin["a"])
            except sqlite3.Error:
                pass
        active_days_map: dict[str, set[str]] = defaultdict(set)
        try:
            for r in self.conn.execute(
                "SELECT person_id,day FROM private_daily WHERE day>=? AND day<=? AND total>0",
                (start_day, end_day)):
                active_days_map[str(r["person_id"])].add(str(r["day"]))
        except sqlite3.Error:
            pass
        aff_map: dict[str, float] = {}
        try:
            if rng.get("kind") == "day":
                for r in self.conn.execute(
                    "SELECT person_id,COALESCE(SUM(hits),0) h FROM person_affection_daily "
                    "WHERE day>=? AND day<=? GROUP BY person_id", (start_day, end_day)):
                    aff_map[str(r["person_id"])] = float(r["h"] or 0)
            else:
                months = rng.get("months")
                if months is None:
                    for r in self.conn.execute(
                        "SELECT person_id,COALESCE(SUM(hits),0) h FROM person_affection_monthly GROUP BY person_id"):
                        aff_map[str(r["person_id"])] = float(r["h"] or 0)
                elif months:
                    qs = ",".join("?" for _ in months)
                    for r in self.conn.execute(
                        "SELECT person_id,COALESCE(SUM(hits),0) h FROM person_affection_monthly "
                        "WHERE ym IN (" + qs + ") GROUP BY person_id", list(months)):
                        aff_map[str(r["person_id"])] = float(r["h"] or 0)
        except sqlite3.Error:
            pass
        overlay_keys = (
            "has_data", "private_total", "private_me", "private_other", "group_me", "group_them",
            "group_effective", "effective_private", "effective_count", "effective_density",
            "effective_density_weekly", "effective_density_score", "total_interaction",
            "base_closeness", "reciprocity", "group_reciprocity", "balance", "contact_index",
            "continuity_index", "continuity_factor", "longest_gap_days", "active_days",
            "inactive_days", "affection_hits", "affection_score", "emotion_index",
            "negative_index", "negative_effect", "relation_index", "interaction_index",
            "closeness", "emotion_factor", "emotion_label", "emotion_self_index",
            "emotion_other_index", "emotion_self_factor", "emotion_self_label",
            "emotion_other_factor", "emotion_other_label", "negative_self_index",
            "negative_other_index", "positive_ratio", "life_ratio", "deep_ratio", "work_ratio",
            "neg_soft_ratio", "neg_conflict_ratio", "emotion_counts", "last_contact_ts",
            "last_private_ts", "last_contact_window_ts",
        )
        for pid, val in out.items():
            try:
                prof = _compose_window_profile(
                    private_total=float(val.get("private_score") or 0),
                    private_me=float(val.get("private_me") or 0),
                    g_me=float(val.get("group_me") or 0),
                    g_them=float(val.get("group_them") or 0),
                    emo_counts=emo_by_pid.get(pid),
                    affection_hits=aff_map.get(pid, 0.0),
                    active_days=active_days_map.get(pid, ()),
                    start_day=start_day, end_day=end_day, as_of_ts=now_ts,
                    last_contact_ts=int(val.get("last_contact_ts") or 0), cfg=cfg,
                )
            except Exception:
                continue
            for k in overlay_keys:
                if k in prof:
                    val[k] = prof[k]
            val["private_score"] = int(prof.get("private_total") or 0)
            val["last_private_ts"] = int(val.get("last_private_ts") or 0)
            val["last_contact_window_ts"] = int(val.get("last_contact_window_ts") or 0)
        ranked = sorted(
            ((pid, val) for pid, val in out.items() if pid not in self_ids),
            key=lambda kv: (-kv[1]["relation_index"], -kv[1]["closeness"], kv[0]),
        )
        for idx, (pid, val) in enumerate(ranked, 1):
            val["closeness_rank"] = idx
        for pid, val in out.items():
            val.setdefault("closeness_rank", 0)
        return _people_cache_put(ckey, out)

    def _trend_all(self, pid: str, window: Any = DEFAULT_WINDOW,
                   current_closeness: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Non-overlapping segment trend: each point scores only its own segment.

        Units follow the selected window (1m day / 3m week / 6m-12m month /
        2y-5y quarter / all year). No rolling recency smoothing is applied inside a
        segment, so real rises and declines remain visible. Empty segments are
        returned with has_data=false (no fabricated values).
        """
        cfg = self.get_scoring_config()
        aw = float(cfg["group"]["activity_weight"])
        mode = self._normalize_window(window)
        spec = SCORE_WINDOWS[mode]
        now_ts = _now()
        today_d = date.fromtimestamp(now_ts)
        today_s = today_d.isoformat()
        self_pid = self._self_pid()
        pens = self._group_pen_map()
        segs = self._trend_segments(mode, now_ts, pid)

        priv_d: dict[str, tuple[float, float, int]] = {}
        for r in self.conn.execute(
            "SELECT day,total,me,last_ts FROM private_daily WHERE person_id=?", (pid,)):
            priv_d[str(r["day"])] = (float(r["total"] or 0), float(r["me"] or 0), int(r["last_ts"] or 0))
        priv_m: dict[str, tuple[float, float, int]] = {}
        for r in self.conn.execute(
            "SELECT ym,total,me,last_ts FROM private_monthly WHERE person_id=?", (pid,)):
            priv_m[str(r["ym"])] = (float(r["total"] or 0), float(r["me"] or 0), int(r["last_ts"] or 0))
        emo_cols = [c for c in self._emo_cols_sql().split(",") if c != "person_id"]
        emo_d: dict[str, dict[str, int]] = {}
        try:
            for r in self.conn.execute(
                "SELECT day," + ",".join(emo_cols) + " FROM person_emotion_daily WHERE person_id=?", (pid,)):
                emo_d[str(r["day"])] = {c: int(r[c] or 0) for c in emo_cols}
        except sqlite3.Error:
            pass
        emo_m: dict[str, dict[str, int]] = {}
        try:
            for r in self.conn.execute(
                "SELECT ym," + ",".join(emo_cols) + " FROM person_emotion_monthly WHERE person_id=?", (pid,)):
                emo_m[str(r["ym"])] = {c: int(r[c] or 0) for c in emo_cols}
        except sqlite3.Error:
            pass
        aff_d: dict[str, float] = {}
        aff_m: dict[str, float] = {}
        try:
            for r in self.conn.execute("SELECT day,hits FROM person_affection_daily WHERE person_id=?", (pid,)):
                aff_d[str(r["day"])] = float(r["hits"] or 0)
            for r in self.conn.execute("SELECT ym,hits FROM person_affection_monthly WHERE person_id=?", (pid,)):
                aff_m[str(r["ym"])] = float(r["hits"] or 0)
        except sqlite3.Error:
            pass
        gday: dict[str, list[float]] = {}
        gmonth: dict[str, list[float]] = {}
        if self_pid:
            for r in self.conn.execute(
                "SELECT chat_id,day,src,dst,weight,last_ts FROM group_pair_daily "
                "WHERE (src=? AND dst=?) OR (src=? AND dst=?)", (self_pid, pid, pid, self_pid)):
                cid = str(r["chat_id"]); pen = pens.get(cid, 0.0)
                if pen <= 0:
                    continue
                key = str(r["day"]); rec = gday.setdefault(key, [0.0, 0.0, 0.0])
                w = float(r["weight"] or 0) * aw * pen
                if str(r["src"]) == self_pid:
                    rec[0] += w
                else:
                    rec[1] += w
                rec[2] = max(rec[2], float(r["last_ts"] or 0))
            for r in self.conn.execute(
                "SELECT chat_id,ym,src,dst,weight,last_ts FROM group_pair_monthly "
                "WHERE (src=? AND dst=?) OR (src=? AND dst=?)", (self_pid, pid, pid, self_pid)):
                cid = str(r["chat_id"]); pen = pens.get(cid, 0.0)
                if pen <= 0:
                    continue
                key = str(r["ym"]); rec = gmonth.setdefault(key, [0.0, 0.0, 0.0])
                w = float(r["weight"] or 0) * aw * pen
                if str(r["src"]) == self_pid:
                    rec[0] += w
                else:
                    rec[1] += w
                rec[2] = max(rec[2], float(r["last_ts"] or 0))

        def _sum_emo(acc: dict[str, int], src: Mapping[str, int]) -> None:
            for c in emo_cols:
                acc[c] += int(src.get(c, 0) or 0)

        rows: list[dict[str, Any]] = []
        for seg in segs:
            start_day, end_day = seg["start_day"], seg["end_day"]
            p_tot = p_me = 0.0
            last_private = 0; last_group = 0
            emo_acc = {c: 0 for c in emo_cols}
            aff = 0.0
            active: list[str] = []
            g_me = g_them = 0.0
            if seg["kind"] == "day":
                for d in sorted(priv_d):
                    if start_day <= d <= end_day:
                        tot, me, last = priv_d[d]
                        p_tot += tot; p_me += me; last_private = max(last_private, last)
                        if tot > 0:
                            active.append(d)
                        if d in emo_d:
                            _sum_emo(emo_acc, emo_d[d])
                        aff += aff_d.get(d, 0.0)
                for d in sorted(gday):
                    if start_day <= d <= end_day:
                        rec = gday[d]
                        g_me += rec[0]; g_them += rec[1]; last_group = max(last_group, int(rec[2]))
            else:
                mset = set(seg.get("months") or [])
                for ym in sorted(priv_m):
                    if ym in mset:
                        tot, me, last = priv_m[ym]
                        p_tot += tot; p_me += me; last_private = max(last_private, last)
                for ym in sorted(emo_m):
                    if ym in mset:
                        _sum_emo(emo_acc, emo_m[ym])
                for ym in mset:
                    aff += aff_m.get(ym, 0.0)
                for d in sorted(priv_d):
                    if start_day <= d <= end_day and priv_d[d][0] > 0:
                        active.append(d)
                for ym in mset:
                    rec = gmonth.get(ym)
                    if rec:
                        g_me += rec[0]; g_them += rec[1]; last_group = max(last_group, int(rec[2]))
            as_of = min(now_ts, self._day_end_ts(end_day)) if end_day < today_s else now_ts
            prof = _compose_window_profile(
                private_total=p_tot, private_me=p_me, g_me=g_me, g_them=g_them,
                emo_counts=emo_acc, affection_hits=aff, active_days=active,
                start_day=start_day, end_day=end_day, as_of_ts=as_of,
                last_contact_ts=max(last_private, last_group), cfg=cfg)
            point: dict[str, Any] = {
                "key": seg["key"], "ym": seg["ym"], "period": seg["period"],
                "label": seg["label"], "unit": seg["unit"],
                "has_data": bool(prof["has_data"]),
            }
            if prof["has_data"]:
                p_other = max(0.0, p_tot - p_me)
                point.update({
                    "relation_index": round(float(prof["relation_index"]), 1),
                    "interaction_index": round(float(prof["interaction_index"]), 1),
                    "emotion_index": round(float(prof["emotion_index"]), 1),
                    "negative_index": round(float(prof["negative_index"]), 1),
                    "contact_index": round(float(prof["contact_index"]), 1),
                    "continuity_index": round(float(prof["continuity_index"]), 1),
                    "effective_count": round(float(prof["effective_count"]), 2),
                    "effective_density": round(float(prof["effective_density"]), 2),
                    "reciprocity": round(float(prof["reciprocity"]), 4),
                    "closeness": round(float(prof["closeness"]), 1),
                    "relation_me_to_them": float(_closeness_index(p_me + g_me, cfg)),
                    "relation_them_to_me": float(_closeness_index(p_other + g_them, cfg)),
                    "interaction_me_to_them": float(_closeness_index(p_me + g_me, cfg)),
                    "interaction_them_to_me": float(_closeness_index(p_other + g_them, cfg)),
                    "active_days": int(prof["active_days"]),
                })
            else:
                for k in ("relation_index", "interaction_index", "emotion_index", "negative_index",
                          "contact_index", "continuity_index", "closeness"):
                    point[k] = None
            rows.append(point)

        data_rows = [r for r in rows if r.get("has_data") and r.get("relation_index") is not None]
        cur = data_rows[-1] if data_rows else None
        prev = data_rows[-2] if len(data_rows) >= 2 else None
        delta = metrics_precision.safe_delta(cur.get("relation_index"), prev.get("relation_index")) if (cur and prev) else None
        basis = "calendar_year" if mode == "all" else "non_overlapping_segments"
        return {
            "window": mode, "window_label": spec["label"],
            "unit": "year" if spec.get("trend", ("", 0))[0] == "year_all" else spec.get("trend", ("", 0))[0],
            "basis": basis, "count": len(rows),
            "months": rows,
            "summary": {
                "current": cur.get("relation_index") if cur else None,
                "delta": delta,
                "high": max((float(r["relation_index"]) for r in data_rows), default=None),
                "low": min((float(r["relation_index"]) for r in data_rows), default=None),
                "points": len(data_rows),
            },
        }

    def _effective_polar_map(self) -> dict[str, dict[str, Any]]:
        ckey = (str(self.path), _people_cache_sig(self.path), "polar")
        hit = _people_cache_get(ckey)
        if hit is not None:
            return hit
        with _polar_lock_for(self.path):
            ckey = (str(self.path), _people_cache_sig(self.path), "polar")
            hit = _people_cache_get(ckey)
            if hit is not None:
                return hit
            return self._effective_polar_map_impl(ckey)

    def _effective_polar_map_impl(self, ckey: tuple) -> dict[str, dict[str, Any]]:
        aff_cache: dict[str, dict[str, str]] = {}
        def _aff(key: Any) -> dict[str, str]:
            k = str(key or "")
            hit = aff_cache.get(k)
            if hit is None:
                hit = _affiliation(k)
                aff_cache[k] = hit
            return hit

        rows = self.conn.execute(
            "SELECT pg.person_id, pg.chat_id, pg.group_name, pg.msg_count, p.affiliation, p.source "
            "FROM person_groups pg JOIN persons p ON p.id = pg.person_id"
        ).fetchall()
        group_info: dict[str, dict[str, Any]] = {}
        person_groups: dict[str, list[tuple[str, str, int]]] = {}
        curated_anchors: dict[str, list[tuple[str, int]]] = {}
        for r in rows:
            cid = str(r["chat_id"]); pid = str(r["person_id"])
            gname = r["group_name"] or cid; cnt = int(r["msg_count"] or 0)
            aff_key = str(r["affiliation"] or "")
            dom = _aff(aff_key)["domain"]
            entry = group_info.setdefault(cid, {"name": gname, "doms": []})
            if dom in ("life", "work"):
                entry["doms"].append(dom)
            person_groups.setdefault(pid, []).append((cid, gname, cnt))
            if str(r["source"] or "") != "auto" and dom in ("life", "work") and aff_key not in ("life:other", "work:other"):
                curated_anchors.setdefault(cid, []).append((aff_key, cnt))
        group_domains = {cid: _group_domain(cid, info["name"], info["doms"]) for cid, info in group_info.items()}
        person_counts: dict[str, dict[str, int]] = {}
        for r in rows:
            pid = str(r["person_id"]); cid = str(r["chat_id"])
            dom = group_domains.get(cid)
            counts = person_counts.setdefault(pid, {"life": 0, "work": 0})
            if dom in ("life", "work"):
                counts[dom] += 1
        people_rows = self.conn.execute(
            "SELECT id,relation_type,affiliation,stats_json,is_self,source FROM persons"
        ).fetchall()
        prelim: dict[str, dict[str, Any]] = {}
        auto_cluster_counts: dict[tuple[str, str], int] = {}
        for row in people_rows:
            pid = str(row["id"])
            is_auto = str(row["source"] or "") == "auto"
            stored = _aff(row["affiliation"] if "affiliation" in row.keys() and row["affiliation"]
                                  else _default_affiliation(row["relation_type"], pid))
            stored_dom = stored["domain"]
            if stored_dom == "self":
                prelim[pid] = {"eff": stored, "polar_class": "self", "layout_cluster": stored["key"], "anchor": True}
                continue
            if not is_auto:
                polar_class = "other" if stored["key"] in _OTHER_AFFILIATIONS else stored_dom
                prelim[pid] = {"eff": stored, "polar_class": polar_class, "layout_cluster": stored["key"], "anchor": True}
                continue
            # auto-imported: attach to a curated unit/circle when they share groups
            anchor_scores: dict[str, float] = {}
            for cid, _gname, cnt in person_groups.get(pid, []):
                for aff_key, cm in curated_anchors.get(cid, []):
                    anchor_scores[aff_key] = anchor_scores.get(aff_key, 0.0) + min(cnt, max(1, cm))
            top_group = None
            glist = person_groups.get(pid) or []
            if glist:
                top_group = max(glist, key=lambda t: (t[2], t[0]))
            if anchor_scores:
                anchor = max(anchor_scores.items(), key=lambda kv: (kv[1], kv[0]))[0]
                eff = _aff(anchor)
                polar_class = "other" if anchor in _OTHER_AFFILIATIONS else eff["domain"]
                prelim[pid] = {"eff": eff, "polar_class": polar_class, "layout_cluster": anchor, "anchor": True}
            else:
                polar_class = stored_dom if stored_dom in ("life", "work") else "life"
                prelim[pid] = {"eff": stored, "polar_class": polar_class, "layout_cluster": None,
                               "anchor": False, "stored_dom": stored_dom, "top_group": top_group}
                if top_group:
                    key = (stored_dom, top_group[0])
                    auto_cluster_counts[key] = auto_cluster_counts.get(key, 0) + 1
        ranked_clusters = [k for k, n in sorted(auto_cluster_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:20] if n >= 3]
        allowed_cluster = {(dom, cid) for dom, cid in ranked_clusters}
        out: dict[str, dict[str, Any]] = {}
        for row in people_rows:
            pid = str(row["id"])
            info = prelim[pid]
            eff = info["eff"]
            layout_cluster = info["layout_cluster"]
            if layout_cluster is None:
                tg = info.get("top_group")
                dom = info["eff"]["domain"]
                if tg and (dom, tg[0]) in allowed_cluster:
                    layout_cluster = f"grp:{dom}:{tg[0]}"
                else:
                    layout_cluster = eff["key"]
            stored = _aff(row["affiliation"] if "affiliation" in row.keys() and row["affiliation"]
                                  else _default_affiliation(row["relation_type"], pid))
            out[pid] = {
                "affiliation": eff["key"], "affiliation_label": eff["label"],
                "affiliation_domain": eff["domain"], "affiliation_color": eff["color"],
                "polar_class": info["polar_class"],
                "layout_cluster": layout_cluster,
                "stored_affiliation": stored["key"], "stored_affiliation_label": stored["label"],
                "stored_affiliation_domain": stored["domain"], "stored_affiliation_color": stored["color"],
                "recent_domain": "",
            }
        return _people_cache_put(ckey, out)

    def save_person(self, data: Mapping[str, Any]) -> dict[str, Any]:
        pid = _clean_str(data.get("id"), 80) or ("p_" + uuid.uuid4().hex[:10])
        existing = self.conn.execute("SELECT * FROM persons WHERE id=?", (pid,)).fetchone()
        name = _clean_str(data.get("name"), 120)
        if not name and existing:
            name = existing["name"]
        if not name:
            raise ValueError("人物名称不能为空")
        now = _now()
        relation_type = _clean_str(data.get("relation_type") or (existing["relation_type"] if existing else "other"), 30) or "other"
        if relation_type not in CATEGORY_LABELS:
            relation_type = "other"
        fields_in = data.get("fields")
        fields = _clean_fields(fields_in) if fields_in is not None else (_json_load(existing["fields_json"], {}) if existing else {})
        tags = _clean_tags(data.get("tags")) if "tags" in data else (_json_load(existing["tags_json"], []) if existing else [])
        summary = str(data.get("summary") if "summary" in data else (existing["summary"] if existing else ""))[:MAX_NOTE_CHARS]
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else (_json_load(existing["stats_json"], {}) if existing else {})
        evidence = data.get("evidence") if isinstance(data.get("evidence"), list) else (_json_load(existing["evidence_json"], []) if existing else [])
        display_name = _clean_str(data.get("display_name") or (existing["display_name"] if existing else name), 120)
        short_name = _clean_str(data.get("short_name") or (existing["short_name"] if existing else display_name), 80)
        wxid = _clean_str(data.get("wxid") if "wxid" in data else (existing["wxid"] if existing else ""), 120) or None
        chat_id = _clean_str(data.get("chat_id") if "chat_id" in data else (existing["chat_id"] if existing else ""), 120) or None
        relation_label = _clean_str(data.get("relation_label") if "relation_label" in data else (existing["relation_label"] if existing else ""), 120)
        confidence = _clean_str(data.get("confidence") if "confidence" in data else (existing["confidence"] if existing else ""), 5)
        is_self = 1 if relation_type == "self" or pid == "me" else 0
        if is_self:
            affiliation = "self"
        else:
            cur_aff = (existing["affiliation"] if existing else "") or ""
            affiliation = _clean_str(data.get("affiliation") if "affiliation" in data else cur_aff, 60) or cur_aff
            if not affiliation or affiliation not in AFFILIATIONS or affiliation == "self":
                affiliation = cur_aff if cur_aff in AFFILIATIONS and cur_aff != "self" else _default_affiliation(relation_type, pid)
        rank = data.get("rank") if "rank" in data else (existing["rank"] if existing else None)
        if existing:
            self.conn.execute(
                "UPDATE persons SET rank=?,name=?,display_name=?,short_name=?,wxid=?,chat_id=?,relation_type=?,"
                "relation_label=?,confidence=?,summary=?,fields_json=?,stats_json=?,evidence_json=?,tags_json=?,"
                "affiliation=?,is_self=?,updated_at=? WHERE id=?",
                (rank, name, display_name, short_name, wxid, chat_id, relation_type, relation_label, confidence,
                 summary, json.dumps(fields, ensure_ascii=False), json.dumps(stats, ensure_ascii=False),
                 json.dumps(evidence, ensure_ascii=False), json.dumps(tags, ensure_ascii=False), affiliation, is_self, now, pid),
            )
        else:
            self.conn.execute(
                "INSERT INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,"
                "confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, rank, name, display_name, short_name, wxid, chat_id, relation_type, relation_label, confidence,
                 summary, json.dumps(fields, ensure_ascii=False), json.dumps(stats, ensure_ascii=False),
                 json.dumps(evidence, ensure_ascii=False), json.dumps(tags, ensure_ascii=False),
                 _clean_str(data.get("source") or "manual", 60), affiliation, is_self, now, now),
            )
        if "aliases" in data and isinstance(data.get("aliases"), list):
            self.conn.execute("DELETE FROM aliases WHERE person_id=?", (pid,))
            for a in data["aliases"]:
                if not isinstance(a, Mapping):
                    continue
                alias = _clean_str(a.get("alias"), 120)
                if not alias:
                    continue
                self.conn.execute(
                    "INSERT INTO aliases(person_id,alias,kind,group_id,first_seen,last_seen,count,note) VALUES(?,?,?,?,?,?,?,?)",
                    (pid, alias, _clean_str(a.get("kind") or "alias", 30), _clean_str(a.get("group_id"), 120),
                     _clean_str(a.get("first_seen"), 40), _clean_str(a.get("last_seen"), 40),
                     int(a.get("count") or 0), _clean_str(a.get("note"), 300)),
                )
        self.conn.commit()
        return self.get_person(pid) or {}

    def save_relation(self, data: Mapping[str, Any]) -> dict[str, Any]:
        rid = data.get("id")
        source = _clean_str(data.get("source_id"), 80)
        target = _clean_str(data.get("target_id"), 80)
        if rid:
            old = self.conn.execute("SELECT * FROM relationships WHERE id=?", (int(rid),)).fetchone()
            if not old:
                raise ValueError("关系不存在")
            source = source or old["source_id"]
            target = target or old["target_id"]
            kind = _clean_str(data.get("kind") or old["kind"], 20)
        else:
            kind = _clean_str(data.get("kind") or "other", 20)
        if not source or not target or source == target:
            raise ValueError("关系的两个人物不能为空或相同")
        for pid in (source, target):
            if not self.conn.execute("SELECT 1 FROM persons WHERE id=?", (pid,)).fetchone() and not self.conn.execute("SELECT 1 FROM groups WHERE id=?", (pid,)).fetchone():
                raise ValueError(f"人物或群组不存在：{pid}")
        if kind not in RELATION_KINDS:
            kind = "other"
        ev = data.get("evidence")
        if ev is None:
            ev = _json_load(self.conn.execute("SELECT evidence_json FROM relationships WHERE id=?", (int(rid),)).fetchone()["evidence_json"], []) if rid else []
        if not isinstance(ev, list):
            ev = [str(ev)]
        ev = [str(x)[:1000] for x in ev[:30]]
        now = _now()
        tier = _clean_str(data.get("tier") or "B", 5)
        strength = float(data.get("strength") if data.get("strength") not in (None, "") else 0.5)
        strength = max(0.0, min(1.0, strength))
        confirmed = 1 if data.get("confirmed") else 0
        label = _clean_str(data.get("label") or RELATION_KINDS.get(kind, kind), 160)
        note = str(data.get("note") or "")[:MAX_NOTE_CHARS]
        try:
            if rid:
                self.conn.execute(
                    "UPDATE relationships SET source_id=?,target_id=?,kind=?,label=?,strength=?,tier=?,confirmed=?,note=?,evidence_json=?,updated_at=? WHERE id=?",
                    (source, target, kind, label, strength, tier, confirmed, note, json.dumps(ev, ensure_ascii=False), now, int(rid)),
                )
                new_id = int(rid)
            else:
                cur = self.conn.execute(
                    "INSERT INTO relationships(source_id,target_id,kind,label,strength,tier,confirmed,note,evidence_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(source_id,target_id,kind) DO UPDATE SET label=excluded.label,strength=excluded.strength,tier=excluded.tier,confirmed=excluded.confirmed,note=excluded.note,evidence_json=excluded.evidence_json,updated_at=excluded.updated_at",
                    (source, target, kind, label, strength, tier, confirmed, note, json.dumps(ev, ensure_ascii=False), now, now),
                )
                if cur.lastrowid:
                    new_id = int(cur.lastrowid)
                else:
                    row = self.conn.execute("SELECT id FROM relationships WHERE source_id=? AND target_id=? AND kind=?", (source, target, kind)).fetchone()
                    new_id = int(row["id"]) if row else None
        except sqlite3.Error as exc:
            raise ValueError(f"保存关系失败：{exc}")
        self.conn.commit()
        row = self.conn.execute("SELECT * FROM relationships WHERE id=?", (new_id,)).fetchone() if new_id else None
        if not row:
            raise ValueError("保存关系失败")
        return dict(row)

    def delete_relation(self, rid: Any) -> bool:
        try:
            cur = self.conn.execute("DELETE FROM relationships WHERE id=?", (int(rid),))
            self.conn.commit()
            return cur.rowcount > 0
        except (ValueError, sqlite3.Error):
            return False

    # ------------------------------------------------------------ live refresh
    def _assets_conn(self) -> sqlite3.Connection | None:
        db = Path(getattr(self.cfg.paths, "assets_db", ""))
        if not db.is_file():
            return None
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
            conn.row_factory = sqlite3.Row
            return conn
        except sqlite3.Error:
            return None

    def _recent_classification(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        chat_id = row["chat_id"]
        wxid = row["wxid"]
        rows: Sequence[sqlite3.Row] = []
        window = "最近100条私聊"
        try:
            if chat_id:
                rows = conn.execute(
                    "SELECT content FROM messages WHERE chat_id=? ORDER BY create_time DESC LIMIT 100", (chat_id,)
                ).fetchall()
            if len(rows) < 30:
                sender = wxid or chat_id
                if sender:
                    grows = conn.execute(
                        "SELECT content FROM messages WHERE sender_username=? AND chat_id LIKE '%@chatroom' "
                        "ORDER BY create_time DESC LIMIT 100", (sender,)
                    ).fetchall()
                    if len(grows) > len(rows):
                        rows = grows
                        window = "最近100条群内发言"
        except sqlite3.Error:
            rows = []
        res = _classify_recent_domain(rows)
        res["window"] = window
        return res

    def _refresh_group_metrics(self, conn: sqlite3.Connection) -> None:
        members = {str(r["chat_id"]): int(r["c"] or 0)
                   for r in conn.execute("SELECT chat_id, COUNT(*) c FROM chat_members GROUP BY chat_id")}
        my = {str(r["chat_id"]): int(r["c"] or 0)
              for r in conn.execute("SELECT chat_id, COUNT(*) c FROM messages WHERE is_sender=1 AND chat_id LIKE '%@chatroom' GROUP BY chat_id")}
        speakers = {str(r["chat_id"]): int(r["c"] or 0)
                    for r in conn.execute("SELECT chat_id, COUNT(DISTINCT sender_username) c FROM messages "
                                          "WHERE chat_id LIKE '%@chatroom' AND sender_username IS NOT NULL AND sender_username != '' "
                                          "GROUP BY chat_id")}
        names = {str(r["chat_id"]): (r["display_name"] or "")
                 for r in conn.execute("SELECT chat_id, display_name FROM chats WHERE chat_id LIKE '%@chatroom'")}
        cids = set(members) | set(my) | {str(r[0]) for r in self.conn.execute("SELECT DISTINCT chat_id FROM person_groups")}
        now = _now()
        self.conn.executemany(
            "INSERT INTO group_metrics(chat_id,name,member_count,my_messages,updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET name=excluded.name,member_count=excluded.member_count,"
            "my_messages=excluded.my_messages,updated_at=excluded.updated_at",
            [(cid, names.get(cid, ""), max(members.get(cid, 0), speakers.get(cid, 0)), my.get(cid, 0), now) for cid in cids],
        )

    def _sync_all_assets(self, conn: sqlite3.Connection) -> None:
        """Import every private chat and every group speaker into persons."""
        now = _now()
        year_2026 = int(time.mktime((2026, 1, 1, 0, 0, 0, 0, 0, -1)))
        chat_rows = conn.execute("SELECT chat_id,display_name,kind,msg_count FROM chats").fetchall()
        chat_names = {str(r["chat_id"]): (r["display_name"] or str(r["chat_id"])) for r in chat_rows}
        chat_kinds = {str(r["chat_id"]): (r["kind"] or "") for r in chat_rows}
        contacts: dict[str, str] = {}
        for c in conn.execute("SELECT username,remark,display_name,nick_name,alias FROM contacts"):
            uname = str(c["username"] or "")
            if not uname:
                continue
            nm = _clean_str(c["remark"] or c["display_name"] or c["nick_name"] or c["alias"] or "", 120)
            if nm:
                contacts[uname] = nm
        member_names: dict[str, str] = {}
        for m in conn.execute("SELECT member_username, MAX(display_name) nm FROM chat_members GROUP BY member_username"):
            uname = str(m["member_username"] or "")
            nm = _clean_str(m["nm"] or "", 120)
            if uname and nm:
                member_names[uname] = nm
        private: dict[str, dict[str, int]] = {}
        private_months: dict[tuple[str, str], list[int]] = {}
        private_month_last: dict[tuple[str, str], int] = {}
        private_days: dict[tuple[str, str], list[int]] = {}
        private_emotion: dict[str, list[int]] = {}
        private_emotion_months: dict[tuple[str, str], list[int]] = {}
        private_emotion_days: dict[tuple[str, str], list[int]] = {}
        retention_cutoff = int(now) - DAILY_RETENTION_DAYS * 86400
        for r in conn.execute("SELECT chat_id,is_sender,create_time,content,base_type FROM messages WHERE chat_id NOT LIKE '%@chatroom'"):
            cid = str(r["chat_id"]); ts = int(r["create_time"] or 0); isme = 1 if int(r["is_sender"] or 0) else 0
            bc = int(r["base_type"] or 0)
            raw_c0 = r["content"]
            txt0 = raw_c0 if isinstance(raw_c0, str) else (raw_c0.decode("utf-8", "replace") if isinstance(raw_c0, bytes) else "")
            # Noise/system/marketing/single-char spam should not inflate relationship counts.
            if bc in (10000, 10002) or (bc == 1 and metrics_precision.is_noise_message(txt0, bc)):
                continue
            ym = time.strftime("%Y-%m", time.localtime(ts)) if ts else ""
            day = time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else ""
            st = private.get(cid)
            if st is None:
                st = private[cid] = {"total": 0, "me": 0, "first_ts": ts, "last_ts": ts, "me2026": 0}
            st["total"] += 1; st["me"] += isme
            if ts and (st["first_ts"] == 0 or ts < st["first_ts"]):
                st["first_ts"] = ts
            if ts > st["last_ts"]:
                st["last_ts"] = ts
            if isme and ts >= year_2026:
                st["me2026"] += 1
            if ym:
                pm = private_months.setdefault((cid, ym), [0, 0])
                pm[0] += 1; pm[1] += isme
                if ts > private_month_last.get((cid, ym), 0):
                    private_month_last[(cid, ym)] = ts
            if day and ts >= retention_cutoff:
                pd = private_days.get((cid, day))
                if pd is None:
                    pd = private_days[(cid, day)] = [0, 0, 0]
                pd[0] += 1; pd[1] += isme
                if ts > pd[2]:
                    pd[2] = ts
            if bc != 1:
                continue
            raw_c = r["content"]
            txt = raw_c if isinstance(raw_c, str) else (raw_c.decode("utf-8", "replace") if isinstance(raw_c, bytes) else "")
            if not txt:
                continue
            idx_pair = None
            neg_txt = metrics_precision.clean_negative_text(_EMO_COMFORT_RE.sub("", txt))
            if _EMO_NEG_CONFLICT_RE.search(neg_txt):
                idx_pair = (6, 13)   # neg_conflict / me_neg_conflict
            elif _EMO_NEG_SOFT_RE.search(neg_txt):
                idx_pair = (5, 12)   # neg_soft / me_neg_soft
            elif _EMO_PROMO_RE.search(txt):
                # marketing / service / insurance copy is work content, not warmth
                # even if it contains words like 家人/健康/平安/福利.
                idx_pair = (4, 11)
            elif _EMO_DEEP_RE.search(txt):
                idx_pair = (3, 10)   # deep / me_deep
            elif (_EMO_POS_RE.search(_EMO_NEGATED_POS_RE.sub("", txt)) or _EMO_LIFE_RE.search(txt) or _EMO_GROW_RE.search(txt)):
                idx_pair = (1, 8)    # positive -> me_positive
            elif _EMO_WORK_RE.search(txt):
                idx_pair = (4, 11)   # pure work -> me_work
            ec = private_emotion.get(cid)
            if ec is None:
                ec = private_emotion[cid] = [0] * 14
            ec[0] += 1
            if isme:
                ec[7] += 1
            emc = None
            if ym:
                emc = private_emotion_months.get((cid, ym))
                if emc is None:
                    emc = private_emotion_months[(cid, ym)] = [0] * 14
                emc[0] += 1
                if isme:
                    emc[7] += 1
            emd = None
            if day and ts >= retention_cutoff:
                emd = private_emotion_days.get((cid, day))
                if emd is None:
                    emd = private_emotion_days[(cid, day)] = [0] * 14
                emd[0] += 1
                if isme:
                    emd[7] += 1
            if idx_pair is not None:
                ia, im = idx_pair
                ec[ia] += 1
                if emc is not None: emc[ia] += 1
                if emd is not None: emd[ia] += 1
                if isme:
                    ec[im] += 1
                    if emc is not None: emc[im] += 1
                    if emd is not None: emd[im] += 1
        group_counts: dict[tuple[str, str], int] = {}
        group_sender_total: dict[str, int] = {}
        for r in conn.execute(
            "SELECT chat_id,sender_username FROM messages WHERE chat_id LIKE '%@chatroom' AND sender_username IS NOT NULL"
        ):
            cid = str(r["chat_id"]); uname = str(r["sender_username"]).strip()
            if not uname or uname.endswith("@chatroom"):
                continue
            key = (cid, uname)
            group_counts[key] = group_counts.get(key, 0) + 1
            group_sender_total[uname] = group_sender_total.get(uname, 0) + 1
        self.conn.execute("DELETE FROM persons WHERE source='auto' AND (wxid LIKE '%@chatroom%' OR name LIKE '%@chatroom%')")

        person_rows = self.conn.execute(
            "SELECT id,source,chat_id,wxid,name,display_name,relation_type,affiliation,stats_json,tags_json FROM persons"
        ).fetchall()
        by_ident: dict[str, str] = {}
        existing_ids: set[str] = set()
        stats_map: dict[str, dict[str, Any]] = {}
        source_map: dict[str, str] = {}
        auto_ids: set[str] = set()
        for r in person_rows:
            pid = str(r["id"])
            existing_ids.add(pid); stats_map[pid] = _json_load(r["stats_json"], {}); source_map[pid] = str(r["source"] or "")
            if source_map[pid] == "auto":
                auto_ids.add(pid)
            for ident in (r["chat_id"], r["wxid"]):
                if ident:
                    by_ident[str(ident)] = pid
        new_rows: list[tuple[Any, ...]] = []

        def ensure_person(prefix: str, key: str, chat_id: str | None, wxid: str | None,
                          name: str, tags: list[str], label: str) -> str:
            pid = None
            for ident in (chat_id, wxid):
                if ident and str(ident) in by_ident:
                    pid = by_ident[str(ident)]; break
            if pid is None:
                pid = "auto_" + prefix + "_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
                auto_ids.add(pid)
                if pid not in existing_ids:
                    existing_ids.add(pid); stats_map[pid] = {}; source_map[pid] = "auto"
                    fields = {"身份": [name]}
                    new_rows.append((
                        pid, None, name, name, name[:80], wxid, chat_id, "other", label, "",
                        "自动从微信本地索引导入", json.dumps(fields, ensure_ascii=False), "{}", "[]",
                        json.dumps(tags, ensure_ascii=False), "auto", "", 0, now, now,
                    ))
            for ident in (chat_id, wxid):
                if ident:
                    by_ident[str(ident)] = pid
            return pid

        private_pid: dict[str, str] = {}
        for cid, st in private.items():
            if st["total"] <= 0:
                continue
            kind = chat_kinds.get(cid, "contact")
            name = contacts.get(cid) or chat_names.get(cid) or cid
            if kind in ("contact", "other"):
                label = "私聊联系人"; tags = ["自动导入", "私聊"]
            elif kind == "service":
                label = "服务会话"; tags = ["自动导入", "私聊", "服务"]
            else:
                label = "系统会话"; tags = ["自动导入", "私聊", "系统"]
            wxid = cid if cid.startswith("wxid_") else None
            pid = ensure_person("chat", "chat:" + cid, cid, wxid, name, tags, label)
            private_pid[cid] = pid
        group_pid: dict[str, str] = {}
        for uname in group_sender_total:
            pid = by_ident.get(uname)
            if pid is None:
                name = contacts.get(uname) or member_names.get(uname) or uname
                pid = ensure_person("user", "user:" + uname, None, uname, name, ["自动导入", "群聊成员"], "群聊成员")
            group_pid[uname] = pid
        if new_rows:
            self.conn.executemany(
                "INSERT OR IGNORE INTO persons(id,rank,name,display_name,short_name,wxid,chat_id,relation_type,relation_label,"
                "confidence,summary,fields_json,stats_json,evidence_json,tags_json,source,affiliation,is_self,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", new_rows
            )

        # rebuild all group memberships from messages (all groups, all speakers)
        self.conn.execute("DELETE FROM person_groups")
        pg_rows: list[tuple[Any, ...]] = []
        person_group_count: dict[str, int] = {}
        person_domain_counts: dict[str, dict[str, int]] = {}
        sender_pids: dict[str, str] = {}
        for (cid, uname), cnt in group_counts.items():
            pid = group_pid.get(uname) or by_ident.get(uname)
            if not pid:
                continue
            sender_pids[uname] = pid
            gname = chat_names.get(cid) or cid
            pg_rows.append((pid, cid, gname, int(cnt)))
            person_group_count[pid] = person_group_count.get(pid, 0) + 1
        if pg_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO person_groups(person_id,chat_id,group_name,msg_count,rank,first_seen,last_seen) VALUES(?,?,?,?,0,'','')",
                pg_rows,
            )
        self.conn.execute("DELETE FROM private_monthly")
        pm_rows: list[tuple[Any, ...]] = []
        for (cid, ym), (tot, me_n) in private_months.items():
            pid = private_pid.get(cid)
            if pid:
                pm_rows.append((pid, ym, int(tot), int(me_n), int(private_month_last.get((cid, ym), 0))))
        if pm_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO private_monthly(person_id,ym,total,me,last_ts) VALUES(?,?,?,?,?)", pm_rows)
        self.conn.execute("DELETE FROM private_daily")
        pd_rows: list[tuple[Any, ...]] = []
        for (cid, day), (tot, me_n, last_ts) in private_days.items():
            pid = private_pid.get(cid)
            if pid:
                pd_rows.append((pid, day, int(tot), int(me_n), int(last_ts)))
        if pd_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO private_daily(person_id,day,total,me,last_ts) VALUES(?,?,?,?,?)", pd_rows)
        col_suffix = "total,positive,life,deep,work,neg_soft,neg_conflict,me_total,me_positive,me_life,me_deep,me_work,me_neg_soft,me_neg_conflict"
        self.conn.execute("DELETE FROM person_emotion")
        emo_rows: list[tuple[Any, ...]] = []
        for cid, ec in private_emotion.items():
            pid = private_pid.get(cid)
            if pid:
                emo_rows.append((pid, *[int(x) for x in ec], now))
        if emo_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO person_emotion(person_id," + col_suffix + ",updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", emo_rows)
        self.conn.execute("DELETE FROM person_emotion_monthly")
        emo_month_rows: list[tuple[Any, ...]] = []
        for (cid, ym), emc in private_emotion_months.items():
            pid = private_pid.get(cid)
            if pid:
                emo_month_rows.append((pid, ym, *[int(x) for x in emc]))
        if emo_month_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO person_emotion_monthly(person_id,ym," + col_suffix + ") "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", emo_month_rows)
        self.conn.execute("DELETE FROM person_emotion_daily")
        emo_day_rows: list[tuple[Any, ...]] = []
        for (cid, day), emd in private_emotion_days.items():
            pid = private_pid.get(cid)
            if pid:
                emo_day_rows.append((pid, day, *[int(x) for x in emd]))
        if emo_day_rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO person_emotion_daily(person_id,day," + col_suffix + ") "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", emo_day_rows)
        curated_group_doms: dict[str, list[str]] = {}
        for r in self.conn.execute(
            "SELECT pg.chat_id, p.affiliation FROM person_groups pg JOIN persons p ON p.id=pg.person_id WHERE p.source != 'auto'"
        ):
            dom = _affiliation(r["affiliation"])["domain"]
            if dom in ("life", "work"):
                curated_group_doms.setdefault(str(r["chat_id"]), []).append(dom)
        all_group_cids = {cid for (cid, _u) in group_counts}
        group_domain = {cid: _group_domain(cid, chat_names.get(cid, cid), curated_group_doms.get(cid, []))
                        for cid in all_group_cids}
        for (cid, uname), cnt in group_counts.items():
            pid = sender_pids.get(uname)
            if not pid:
                continue
            dom = group_domain.get(cid, "work")
            counts = person_domain_counts.setdefault(pid, {"life": 0, "work": 0})
            counts[dom] += 1

        private_by_pid: dict[str, dict[str, int]] = {}
        private_cid_by_pid: dict[str, str] = {}
        for cid, st in private.items():
            pid = private_pid.get(cid)
            if pid:
                private_by_pid[pid] = st
                private_cid_by_pid[pid] = cid
        group_total_by_pid: dict[str, int] = {}
        for uname, total in group_sender_total.items():
            pid = sender_pids.get(uname) or group_pid.get(uname) or by_ident.get(uname)
            if pid:
                group_total_by_pid[pid] = group_total_by_pid.get(pid, 0) + total
        for pid in list(stats_map.keys()):
            st = stats_map.setdefault(pid, {})
            if pid in private_by_pid:
                ps = private_by_pid[pid]
                me = int(ps["me"]); total = int(ps["total"])
                st.update({
                    "total": total, "me": me, "other": max(0, total - me),
                    "first": _month_ts(ps["first_ts"]), "last": _month_ts(ps["last_ts"]),
                    "first_ts": int(ps["first_ts"]), "last_ts": int(ps["last_ts"]),
                    "me2026": int(ps["me2026"]),
                    "bucket": "2026" if int(ps["me2026"]) > 0 else (time.strftime("%Y", time.localtime(int(ps["last_ts"]))) if ps["last_ts"] else ""),
                })
            elif "total" not in st:
                st["total"] = 0
            st["group_total"] = int(group_total_by_pid.get(pid, 0))
            st["groups"] = int(person_group_count.get(pid, 0))

        auto_aff: dict[str, str] = {}
        for pid in auto_ids:
            counts = person_domain_counts.get(pid, {"life": 0, "work": 0})
            if counts["work"] > 0 and counts["life"] == 0:
                aff = "work:other"
            else:
                aff = "life:other"
            auto_aff[pid] = aff

        auto_updates = []
        other_updates = []
        for pid, st in stats_map.items():
            js = json.dumps(st, ensure_ascii=False)
            if pid in auto_ids:
                auto_updates.append((js, auto_aff.get(pid, "life:other"), now, pid))
            else:
                other_updates.append((js, now, pid))
        if other_updates:
            self.conn.executemany("UPDATE persons SET stats_json=?,updated_at=? WHERE id=?", other_updates)
        if auto_updates:
            self.conn.executemany("UPDATE persons SET stats_json=?,affiliation=?,updated_at=? WHERE id=?", auto_updates)
        self.conn.commit()
        return len(stats_map)

    def refresh_metrics(self, person_ids: Sequence[str] | None = None) -> dict[str, Any]:
        conn = self._assets_conn()
        if conn is None:
            return {"ok": False, "error": "assets.db 不存在或无法读取"}
        t0 = time.time()
        now = _now()
        people_rows = self.conn.execute("SELECT * FROM persons").fetchall()
        if person_ids:
            wanted = set(person_ids)
            people_rows = [r for r in people_rows if r["id"] in wanted]
        else:
            people_rows = [r for r in people_rows if str(r["source"] or "") != "auto"]
        person_by_identity: dict[str, str] = {}
        for r in people_rows:
            for ident in (r["chat_id"], r["wxid"]):
                if ident:
                    person_by_identity[str(ident)] = r["id"]
        # also map every person's chat_id/wxid for group speaker matching
        for r in self.conn.execute("SELECT id,chat_id,wxid FROM persons").fetchall():
            for ident in (r["chat_id"], r["wxid"]):
                if ident:
                    person_by_identity[str(ident)] = r["id"]
        year_2026 = int(time.mktime((2026, 1, 1, 0, 0, 0, 0, 0, -1)))
        refreshed = 0
        try:
            chat_names = {r["chat_id"]: r["display_name"] for r in conn.execute("SELECT chat_id,display_name FROM chats")}
            chat_meta = {r["chat_id"]: dict(r) for r in conn.execute("SELECT chat_id,display_name,kind,msg_count,last_ts FROM chats")}
            for row in people_rows:
                pid = row["id"]
                chat_id = row["chat_id"]
                stats = _json_load(row["stats_json"], {})
                fields = _json_load(row["fields_json"], {})
                if chat_id and chat_id in chat_meta:
                    meta = chat_meta[chat_id]
                    stat = conn.execute(
                        "SELECT count(*) n, coalesce(sum(is_sender),0) me, min(create_time) first_ts, max(create_time) last_ts,"
                        " coalesce(sum(CASE WHEN is_sender=1 AND create_time>=? THEN 1 ELSE 0 END),0) me2026,"
                        " max(CASE WHEN is_sender=1 THEN create_time END) last_me_ts,"
                        " max(CASE WHEN is_sender=0 THEN create_time END) last_other_ts,"
                        " count(DISTINCT date(create_time,'unixepoch','localtime')) active_days "
                        "FROM messages WHERE chat_id=?",
                        (year_2026, chat_id)).fetchone()
                    me2026 = int(stat["me2026"] or 0)
                    total = int(stat["n"] or 0); me = int(stat["me"] or 0)
                    stats.update({
                        "total": total, "me": me, "other": max(0, total - me),
                        "first": _month_ts(stat["first_ts"]), "last": _month_ts(stat["last_ts"]),
                        "first_ts": int(stat["first_ts"] or 0), "last_ts": int(stat["last_ts"] or 0),
                        "last_me_ts": int(stat["last_me_ts"] or 0), "last_other_ts": int(stat["last_other_ts"] or 0),
                        "me2026": int(me2026 or 0),
                        "active_days": int(stat["active_days"] or 0),
                        "bucket": "2026" if int(me2026 or 0) > 0 else (time.strftime("%Y", time.localtime(int(stat["last_ts"] or 0))) if stat["last_ts"] else ""),
                        "chat_name": meta.get("display_name") or "",
                    })
                    # contact details / aliases
                    c = conn.execute("SELECT username,display_name,remark,nick_name,alias FROM contacts WHERE username=?", (chat_id,)).fetchone()
                    wxid = row["wxid"]
                    if c:
                        if not wxid and str(c["username"] or "").startswith("wxid_"):
                            wxid = c["username"]
                        existing_alias = {a["alias"] for a in self.conn.execute("SELECT alias FROM aliases WHERE person_id=?", (pid,))}
                        for val, kind in ((c["remark"], "remark"), (c["nick_name"], "nickname"), (c["alias"], "wechat_id")):
                            val = _clean_str(val, 120)
                            if val and val not in existing_alias:
                                self.conn.execute("INSERT INTO aliases(person_id,alias,kind) VALUES(?,?,?)", (pid, val, kind))
                                existing_alias.add(val)
                    if "数据" in fields:
                        # keep concise live line only if it was auto-generated; curated profile lines are preserved
                        pass
                    else:
                        fields["数据"] = [self._data_line(stats)]
                    # group memberships for this person via sender_username = chat_id (for direct contacts)
                    username = chat_id if chat_id in chat_meta else None
                    if username and not str(username).startswith("@") and not str(username).endswith("@chatroom"):
                        g = conn.execute(
                            "SELECT chat_id, count(*) c, min(create_time) f, max(create_time) l FROM messages "
                            "WHERE sender_username=? AND chat_id LIKE '%@chatroom' GROUP BY chat_id ORDER BY c DESC LIMIT 30",
                            (username,)).fetchall()
                        if g:
                            self.conn.execute("DELETE FROM person_groups WHERE person_id=?", (pid,))
                            for i, gr in enumerate(g, 1):
                                gid = gr["chat_id"]
                                self.conn.execute(
                                    "INSERT OR REPLACE INTO person_groups(person_id,chat_id,group_name,msg_count,rank,first_seen,last_seen) VALUES(?,?,?,?,?,?,?)",
                                    (pid, gid, chat_names.get(gid, gid), int(gr["c"] or 0), i, _iso_ts(gr["f"]), _iso_ts(gr["l"])),
                                )
                            stats["groups"] = len(g)
                    self.conn.execute(
                        "UPDATE persons SET wxid=?,chat_id=?,stats_json=?,fields_json=?,updated_at=? WHERE id=?",
                        (wxid, chat_id, json.dumps(stats, ensure_ascii=False), json.dumps(fields, ensure_ascii=False), now, pid),
                    )
                    refreshed += 1
            # curated group top speakers + membership counts (only on full refresh;
            # a single-person refresh stays fast by skipping full-group scans)
            group_rows = self.conn.execute("SELECT id,chat_id FROM groups").fetchall() if person_ids is None else []
            for grow in group_rows:
                gid = grow["id"]; chat_id = grow["chat_id"]
                if not chat_id:
                    continue
                top = conn.execute(
                    "SELECT sender_username, max(sender_name) name, count(*) c, min(create_time) f, max(create_time) l FROM messages "
                    "WHERE chat_id=? AND sender_username IS NOT NULL GROUP BY sender_username ORDER BY c DESC LIMIT 15",
                    (chat_id,)).fetchall()
                top_simple = []
                for rank_i, tr in enumerate(top, 1):
                    uname = tr["sender_username"]
                    pid = person_by_identity.get(str(uname))
                    top_simple.append({"username": uname, "name": tr["name"] or uname, "count": int(tr["c"] or 0), "person_id": pid})
                    if pid:
                        existing = self.conn.execute("SELECT msg_count FROM person_groups WHERE person_id=? AND chat_id=?", (pid, chat_id)).fetchone()
                        if not existing or int(existing["msg_count"] or 0) < int(tr["c"] or 0):
                            self.conn.execute(
                                "INSERT OR REPLACE INTO person_groups(person_id,chat_id,group_name,msg_count,rank,first_seen,last_seen) VALUES(?,?,?,?,?,?,?)",
                                (pid, chat_id, chat_names.get(chat_id, ""), int(tr["c"] or 0), rank_i, _iso_ts(tr["f"]), _iso_ts(tr["l"])),
                            )
                gstats = _json_load(self.conn.execute("SELECT stats_json FROM groups WHERE id=?", (gid,)).fetchone()["stats_json"], {})
                gstats["total"] = int(conn.execute("SELECT count(*) FROM messages WHERE chat_id=?", (chat_id,)).fetchone()[0])
                gstats["first_ts"] = int(conn.execute("SELECT min(create_time) FROM messages WHERE chat_id=?", (chat_id,)).fetchone()[0] or 0)
                gstats["last_ts"] = int(conn.execute("SELECT max(create_time) FROM messages WHERE chat_id=?", (chat_id,)).fetchone()[0] or 0)
                gstats["top_speakers"] = top_simple
                try:
                    gstats["my_messages"] = int(conn.execute("SELECT count(*) FROM messages WHERE chat_id=? AND is_sender=1", (chat_id,)).fetchone()[0] or 0)
                except sqlite3.Error:
                    gstats["my_messages"] = 0
                self.conn.execute("UPDATE groups SET stats_json=?,updated_at=? WHERE id=?", (json.dumps(gstats, ensure_ascii=False), now, gid))
            ev_stats = None
            aff_stats = None
            if person_ids is None:
                total_synced = self._sync_all_assets(conn)
                refreshed = max(refreshed, total_synced)
                ev_stats = self._extract_group_events(conn)
                aff_stats = self._rebuild_affinity_and_layout()
            if person_ids is None or not self.conn.execute("SELECT 1 FROM group_metrics LIMIT 1").fetchone():
                self._refresh_group_metrics(conn)
            dim_stats = scan_private_dimensions(self.conn, conn, None if person_ids is None else set(person_ids))
            dim_only_pid = next(iter(person_ids)) if person_ids is not None and len(person_ids) == 1 else None
            dim_snaps = ensure_dimension_snapshots(self.conn, rebuild=(person_ids is None),
                                                   friend_gate=float(self.get_scoring_config().get("dimensions", {}).get("friend_gate", 60.0)),
                                                   only_pid=dim_only_pid)
            meta_payload = {"at": now, "seconds": round(time.time() - t0, 2), "persons": refreshed}
            if ev_stats:
                meta_payload["events"] = ev_stats
            if aff_stats:
                meta_payload["affinity"] = aff_stats
            meta_payload["dimensions"] = {"snapshots": dim_snaps, **(dim_stats or {})}
            self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('last_refresh',?)", (json.dumps(meta_payload, ensure_ascii=False),))
            self.conn.commit()
        finally:
            conn.close()
            _clear_people_cache()
        return {"ok": True, "refreshed": refreshed, "seconds": round(time.time() - t0, 2)}

    @staticmethod
    def _data_line(stats: Mapping[str, Any]) -> str:
        total = int(stats.get("total") or 0)
        me = int(stats.get("me") or 0)
        other = max(0, total - me)
        return (f"单聊 {total:,} 条（你发 {me:,} / 对方 {other:,}）；首末联系 {stats.get('first','?')} → {stats.get('last','?')}；"
                f"2026 你发 {int(stats.get('me2026') or 0):,} 条。")

    def chat_candidates(self, q: str = "", limit: int = 20) -> list[dict[str, Any]]:
        conn = self._assets_conn()
        if conn is None:
            return []
        try:
            existing = {str(r[0]) for r in self.conn.execute("SELECT chat_id FROM persons WHERE chat_id IS NOT NULL")}
            ql = (q or "").strip()
            if ql:
                like = "%" + ql.replace("%", "\\%").replace("_", "\\_") + "%"
                rows = conn.execute(
                    "SELECT chat_id,display_name,kind,msg_count,last_ts FROM chats WHERE kind IN ('contact','other','service') "
                    "AND (display_name LIKE ? ESCAPE '\\' OR chat_id LIKE ? ESCAPE '\\') ORDER BY msg_count DESC LIMIT ?",
                    (like, like, max(50, limit * 4))).fetchall()
            else:
                rows = conn.execute(
                    "SELECT chat_id,display_name,kind,msg_count,last_ts FROM chats WHERE kind IN ('contact','other','service') "
                    "ORDER BY msg_count DESC LIMIT ?", (max(50, limit * 4),)).fetchall()
            out = []
            for r in rows:
                if r["chat_id"] in existing:
                    continue
                out.append({"chat_id": r["chat_id"], "name": r["display_name"] or r["chat_id"], "kind": r["kind"],
                            "msg_count": int(r["msg_count"] or 0), "last_ts": r["last_ts"]})
                if len(out) >= limit:
                    break
            return out
        finally:
            conn.close()

    def add_person_from_chat(self, data: Mapping[str, Any]) -> dict[str, Any]:
        chat_id = _clean_str(data.get("chat_id"), 120)
        if not chat_id:
            raise ValueError("缺少 chat_id")
        conn = self._assets_conn()
        if conn is None:
            raise ValueError("assets.db 不可用")
        try:
            row = conn.execute("SELECT chat_id,display_name,kind,msg_count,last_ts FROM chats WHERE chat_id=?", (chat_id,)).fetchone()
            if not row:
                raise ValueError("会话不存在")
            name = _clean_str(data.get("name") or row["display_name"] or chat_id, 120)
            pid = "chat_" + re.sub(r"[^0-9A-Za-z_]", "_", chat_id)[:60]
            if self.conn.execute("SELECT 1 FROM persons WHERE id=?", (pid,)).fetchone():
                pid = pid + "_" + uuid.uuid4().hex[:4]
            fields = _clean_fields(data.get("fields") or {})
            if not fields:
                fields = {
                    "身份": [f"微信会话：{name}", f"chat_id：{chat_id}"],
                    "数据": [f"会话消息 {int(row['msg_count'] or 0):,} 条（同步时计数）"],
                }
            return self.save_person({
                "id": pid, "name": name, "display_name": name, "short_name": name, "chat_id": chat_id,
                "relation_type": data.get("relation_type") or "other", "relation_label": data.get("relation_label") or "未分类",
                "affiliation": data.get("affiliation") or _default_affiliation(str(data.get("relation_type") or "other"), pid),
                "summary": data.get("summary") or "", "fields": fields, "tags": data.get("tags") or ["手动添加"],
                "wxid": chat_id if str(chat_id).startswith("wxid_") else None,
            })
        finally:
            conn.close()

    def delete_person(self, pid: str) -> bool:
        pid = _clean_str(pid, 80)
        if not pid or pid == "me":
            return False
        cur = self.conn.execute("DELETE FROM persons WHERE id=?", (pid,))
        self.conn.commit()
        return cur.rowcount > 0


def _handle_api_inner(method: str, path: str, params: Mapping[str, str], body: Mapping[str, Any], cfg: Any) -> tuple[int, dict[str, Any]]:
    store = PeopleStore(cfg)
    try:
        if method == "GET":
            # Prewarm is background-only and never blocks person detail requests.
            if path.startswith("/api/people/") and path != "/api/people/person":
                ensure_people_prewarm(cfg)
            if path == "/api/people/overview":
                return 200, {"ok": True, "overview": store.overview()}
            if path == "/api/people/list":
                items = store.list_persons(
                    q=str(params.get("q") or ""), category=str(params.get("category") or ""),
                    tag=str(params.get("tag") or ""), sort=str(params.get("sort") or "rank"),
                    relation=str(params.get("relation") or ""),
                    group_only=str(params.get("group_only") or "").strip().lower() in ("1", "true", "yes"),
                    has_note=str(params.get("has_note") or "").strip().lower() in ("1", "true", "yes"),
                    has_ai=str(params.get("has_ai") or "").strip().lower() in ("1", "true", "yes"),
                    window=str(params.get("window") or DEFAULT_WINDOW))
                total = len(items)
                brief = str(params.get("brief") or "").strip().lower() in ("1", "true", "yes")
                try:
                    offset = max(0, int(str(params.get("offset") or "0")))
                except ValueError:
                    offset = 0
                try:
                    limit = max(0, int(str(params.get("limit") or "0")))
                except ValueError:
                    limit = 0
                if brief:
                    items = [_brief_person(x) for x in items]
                if offset or limit:
                    items = items[offset: offset + limit] if limit else items[offset:]
                payload: dict[str, Any] = {"ok": True, "items": items, "total": total,
                                           "categories": store.categories(), "affiliations": store.affiliations()}
                if brief:
                    payload["brief"] = True
                if offset or limit:
                    payload["offset"] = offset
                    payload["limit"] = limit or total
                return 200, payload
            if path == "/api/people/person":
                pid = str(params.get("id") or "")
                include_love = str(params.get("include_love") or "").strip().lower() in ("1", "true", "yes", "on")
                person = store.get_person(pid, str(params.get("window") or params.get("decay") or DEFAULT_WINDOW),
                                          include_love=include_love)
                if not person:
                    return 404, {"ok": False, "error": "not_found", "message": "人物不存在"}
                return 200, {"ok": True, "person": person}
            if path == "/api/people/chat_candidates":
                return 200, {"ok": True, "items": store.chat_candidates(str(params.get("q") or ""), int(params.get("limit") or 20))}
            if path == "/api/people/scoring-config":
                return 200, {"ok": True, "config": store.get_scoring_config(), "defaults": DEFAULT_SCORING_CONFIG, "bounds": SCORING_CONFIG_BOUNDS}
            if path == "/api/people/dimensions":
                pid = str(params.get("id") or "")
                include_love = str(params.get("include_love") or "").strip().lower() in ("1", "true", "yes", "on")
                gate = float(store.get_scoring_config().get("dimensions", {}).get("friend_gate", 60.0))
                assets_path = Path(str(getattr(getattr(store.cfg, "paths", None), "assets_db", "") or ""))
                want_love = bool(include_love) and assets_path.is_file()
                if want_love:
                    ensure_love_profile(store.conn, assets_path, pid, friend_gate=gate)
                return 200, {"ok": True, **get_dimension_profile(store.conn, pid, int(params.get("limit") or 12),
                                                                 friend_gate=gate, include_love=want_love,
                                                                 window=str(params.get("window") or DEFAULT_WINDOW))}
            if path == "/api/people/ai/job":
                from .people_ai import get_job
                return 200, {"ok": True, "job": get_job(store.path)}
            if path == "/api/people/ai":
                from .people_ai import get_person_ai
                return 200, {"ok": True, "ai": get_person_ai(store.path, str(params.get("id") or ""))}
            return 404, {"ok": False, "error": "not_found", "message": f"未知接口 {path}"}
        if method == "POST":
            if path == "/api/people/person/save":
                person = store.save_person(body or {})
                return 200, {"ok": True, "person": person}
            if path == "/api/people/person/delete":
                ok = store.delete_person(str((body or {}).get("id") or ""))
                return (200 if ok else 404), {"ok": ok, **({"error": "not_found"} if not ok else {})}
            if path == "/api/people/person/add_chat":
                person = store.add_person_from_chat(body or {})
                return 200, {"ok": True, "person": person}
            if path == "/api/people/relation/save":
                rel = store.save_relation(body or {})
                return 200, {"ok": True, "relationship": rel}
            if path == "/api/people/relation/delete":
                ok = store.delete_relation((body or {}).get("id"))
                return (200 if ok else 404), {"ok": ok}
            if path == "/api/people/refresh":
                pid = (body or {}).get("id")
                res = store.refresh_metrics([str(pid)] if pid else None)
                return 200, res
            if path == "/api/people/scoring-config":
                cfg_out = store.save_scoring_config((body or {}).get("config") if isinstance(body, Mapping) else (body or {}))
                return 200, {"ok": True, "config": cfg_out}
            if path == "/api/people/ai/preview":
                from .people_ai import _humanize_ai_error, preview_story
                from .people_privacy import as_bool
                data = body or {}
                home = str(store.root.parent)
                assets = str(getattr(getattr(store.cfg, "paths", None), "assets_db", ""))
                def _opt_int(v: Any) -> int | None:
                    if v in (None, "", 0, "0"):
                        return None
                    try:
                        return int(float(v))
                    except (TypeError, ValueError):
                        return None
                try:
                    res = preview_story(
                        people_db=store.path, assets_db=assets, home=home,
                        pid=str(data.get("id") or "").strip() or None,
                        scope=str(data.get("scope") or "").strip() or None,
                        limit=_opt_int(data.get("limit")),
                        profile_id=_opt_int(data.get("profile_id")),
                        redact_sensitive=as_bool(data.get("redact_sensitive"), True),
                        max_chars=_opt_int(data.get("max_chars")),
                        remote_limit=_opt_int(data.get("remote_limit")),
                        egress_redact=as_bool(data.get("egress_redact"), True),
                    )
                    return 200, res
                except Exception as exc:  # noqa: BLE001 - human copy only, never prompt text
                    return 200, {"ok": False, "message": _humanize_ai_error(exc)}
            if path == "/api/people/ai/generate":
                from .people_ai import _humanize_ai_error, generate_one
                from .people_privacy import as_bool
                data = body or {}
                pid = str(data.get("id") or "")
                if not pid:
                    return 400, {"ok": False, "error": "bad_request", "message": "缺少 id"}
                home = str(store.root.parent)
                assets = str(getattr(getattr(store.cfg, "paths", None), "assets_db", ""))
                def _opt_int(v: Any) -> int | None:
                    if v in (None, "", 0, "0"):
                        return None
                    try:
                        return int(float(v))
                    except (TypeError, ValueError):
                        return None
                try:
                    res = generate_one(people_db=store.path, assets_db=assets, home=home, pid=pid,
                                       profile_id=data.get("profile_id"), force=bool(data.get("force")),
                                       redact_sensitive=as_bool(data.get("redact_sensitive"), True),
                                       max_chars=_opt_int(data.get("max_chars")),
                                       remote_limit=_opt_int(data.get("remote_limit")),
                                       egress_redact=as_bool(data.get("egress_redact"), True))
                    return 200, res
                except Exception as exc:  # noqa: BLE001 - surface human copy only
                    return 200, {"ok": False, "message": _humanize_ai_error(exc)}
            if path == "/api/people/ai/batch":
                from .people_ai import start_batch
                from .people_privacy import as_bool
                data = body or {}
                home = str(store.root.parent)
                assets = str(getattr(getattr(store.cfg, "paths", None), "assets_db", ""))
                def _opt_int(v: Any) -> int | None:
                    if v in (None, "", 0, "0"):
                        return None
                    try:
                        return int(float(v))
                    except (TypeError, ValueError):
                        return None
                batch_limit = _opt_int(data.get("limit"))
                res = start_batch(people_db=store.path, assets_db=assets, home=home,
                                  scope=str(data.get("scope") or "curated"), limit=batch_limit,
                                  force=bool(data.get("force")), profile_id=data.get("profile_id"),
                                  ids=data.get("ids"),
                                  redact_sensitive=as_bool(data.get("redact_sensitive"), True),
                                  max_chars=_opt_int(data.get("max_chars")),
                                  remote_limit=_opt_int(data.get("remote_limit")),
                                  egress_redact=as_bool(data.get("egress_redact"), True))
                return (200 if res.get("ok") else 409), res
            if path in ("/api/people/ai/edit", "/api/people/ai/confirm", "/api/people/ai/clear",
                        "/api/people/ai/tag", "/api/people/tags"):
                from . import people_ai
                data = body or {}
                pid = str(data.get("id") or "")
                if not pid:
                    return 400, {"ok": False, "error": "bad_request", "message": "缺少 id"}
                window = str(data.get("window") or DEFAULT_WINDOW)
                include_love = bool(data.get("include_love"))
                ai = None
                tags_out = None
                if path == "/api/people/ai/edit":
                    fields = data.get("fields") if isinstance(data.get("fields"), Mapping) else None
                    if fields is None:
                        fields = data.get("result") if isinstance(data.get("result"), Mapping) else data
                    ai = people_ai.save_person_ai_override(store.path, pid, fields or {})
                elif path == "/api/people/ai/confirm":
                    ai = people_ai.confirm_person_ai(store.path, pid, bool(data.get("confirmed", True)))
                elif path == "/api/people/ai/clear":
                    people_ai.clear_person_ai(store.path, pid)
                    ai = None
                elif path == "/api/people/ai/tag":
                    out = people_ai.act_on_suggested_tag(store.path, pid, str(data.get("tag") or ""),
                                                         str(data.get("action") or ""))
                    ai = out.get("ai")
                    tags_out = out.get("tags")
                else:  # /api/people/tags
                    raw_tags = data.get("tags")
                    tags_out = people_ai.save_person_tags(store.path, pid, raw_tags if isinstance(raw_tags, list) else [])
                person = store.get_person(pid, window, include_love=include_love)
                return 200, {"ok": True, "ai": ai, "tags": tags_out, "person": person}
            return 404, {"ok": False, "error": "not_found", "message": f"未知接口 {path}"}
        return 405, {"ok": False, "error": "method_not_allowed"}
    except ValueError as exc:
        return 400, {"ok": False, "error": "bad_request", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": "internal", "message": f"{type(exc).__name__}: {exc}"}
    finally:
        store.close()


def handle_api(method: str, path: str, params: Mapping[str, str], body: Mapping[str, Any], cfg: Any) -> tuple[int, dict[str, Any]]:
    """Read-only response cache (auto-invalidated by people.sqlite/WAL mtime)."""
    if method == "GET" and "/ai" not in path:
        try:
            work = getattr(getattr(cfg, "paths", None), "work_dir", "")
            dbp = Path(work).expanduser().parent / "people" / "people.sqlite"
            key = (str(dbp), _people_cache_sig(dbp), path,
                   tuple(sorted((str(k), str(v)) for k, v in params.items())))
            hit = _people_cache_get(key)
            if hit is not None:
                return 200, hit
            status, payload = _handle_api_inner(method, path, params, body, cfg)
            if status == 200 and isinstance(payload, dict):
                _people_cache_put(key, payload)
            return status, payload
        except Exception:
            pass
    status, payload = _handle_api_inner(method, path, params, body, cfg)
    if method == "POST":
        _clear_people_cache()
    return status, payload
