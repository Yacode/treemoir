"""Relationship dimension scoring (friendship 4 dims + love 3 dims).

Local-only, read-only scan of assets.db; stores monthly aggregates and quarterly
snapshots in people.sqlite. Scores every quarter use only messages inside that
calendar quarter; current quarter is quarter-to-date.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from pathlib import Path
from collections import defaultdict
from typing import Any, Mapping

LOVE_SCAN_LIMIT = 20000  # 3.3.4: bound single very-large chat love scan (cached)


DIMS_FRIEND = [
    ("experience", "共同经历"),
    ("interests", "共同兴趣"),
    ("support", "相互支持陪伴"),
    ("values", "相同价值观"),
]
DIMS_LOVE = [
    ("physical", "生理/亲密吸引"),
    ("moral", "道德与安全感"),
    ("friendship_base", "友谊基础"),
]

_COLS = ["msgs", "me_msgs", "other_msgs", "text_msgs", "active_days",
         "event_hits", "event_me", "event_other",
         "interest_hits", "interest_me", "interest_other", "interest_mask",
         "support_hits", "support_me", "support_other",
         "value_hits", "value_me", "value_other",
         "romance_hits", "romance_me", "romance_other", "romance_mask",
         "moral_hits", "moral_me", "moral_other", "conflict_hits"]

_EVENT = re.compile(r"吃饭|请客|火锅|烧烤|咖啡|奶茶|喝酒|干杯|聚餐|聚会|生日|结婚|婚礼|过年|春节|中秋|端午|五一|十一|放假|旅游|旅行|自驾|爬山|露营|电影|演唱会|ktv|唱歌|逛街|购物|礼物|红包|搬家|装修|烧烤|周末|孩子|女儿|儿子|爸妈|妈妈|爸爸|家人|爷爷|奶奶|外婆|外公|医院|看病|体检|生病|感冒|发烧|手术|怀孕|宝宝|接你|送你|来找你|见面|拍照|照片", re.I)
_INTEREST_CATS = [
    ("game", re.compile(r"游戏|吃鸡|开黑|王者|荣耀|英雄联盟|lol|steam|switch|原神|副本|上分|排位", re.I)),
    ("sport", re.compile(r"健身|跑步|篮球|足球|羽毛球|网球|游泳|爬山|徒步|骑行|钓鱼|滑雪|运动", re.I)),
    ("food", re.compile(r"美食|好吃|火锅|烧烤|咖啡|奶茶|喝酒|茶叶|做饭|菜谱|餐厅|探店|小吃", re.I)),
    ("media", re.compile(r"电影|电视剧|综艺|动漫|追剧|音乐|演唱会|歌手|小说|读书|书籍|播客", re.I)),
    ("travel", re.compile(r"旅游|旅行|自驾|景点|民宿|酒店|机票|火车|出发|度假|风景", re.I)),
    ("tech", re.compile(r"手机|电脑|显卡|键盘|相机|摄影|无人机|编程|代码|ai|智能体|软件|硬件", re.I)),
    ("pet", re.compile(r"猫|狗|宠物|铲屎|遛狗|猫粮|狗粮", re.I)),
    ("fitness", re.compile(r"健身|跑步|瑜伽|减肥|增肌|锻炼|体重", re.I)),
    ("study", re.compile(r"学习|课程|考试|读书|英语|考研|证书|培训|复盘|成长", re.I)),
    ("car", re.compile(r"汽车|车|开车|自驾|加油|保养|年检|洗车|驾照|停车", re.I)),
    ("shopping", re.compile(r"衣服|穿搭|鞋|包|护肤|化妆|购物|淘宝|京东|优惠|折扣", re.I)),
]
_SUPPORT = re.compile(r"注意身体|保重|照顾好自己|辛苦了|辛苦啦|加油|别担心|不要担心|没事吧|还好吗|怎么了|不舒服|感冒|发烧|早点休息|睡觉吧|晚安|注意安全|路上小心|我帮你|我来帮你|需要帮忙|我陪你|陪你|别难过|不要难过|有我在|别怕|抱抱|摸摸头|等你|接你|送你|给你买|记得吃|按时吃药|多喝水|吃饭了吗|到家了吗|节日快乐|生日快乐|新年快乐|祝你|顺利|平安|健康|心疼|担心|想你", re.I)
_VALUE = re.compile(r"诚信|诚实|信任|靠谱|责任|负责|原则|底线|三观|价值观|人生观|家庭观|金钱观|尊重|体谅|包容|理解|承诺|答应|说到做到|正直|善良|踏实|担当|未来|规划|打算|理想|目标|意义|成长|努力|一起|家人|父母|孩子", re.I)
_ROMANCE = [
    ("petname", re.compile(r"(?<!你)(?<!我)(?<!他)(?<!她)(?:老婆|老公)(?!的)|亲爱的|宝贝|宝宝|亲爱的你", re.I)),
    ("love", re.compile(r"爱你|喜欢你|好想你|想你了|想念你|想见你|么么|亲亲|抱抱|想抱抱|想亲", re.I)),
    ("flirt", re.compile(r"好可爱|真可爱|好漂亮|真漂亮|好美|真美|心动|好想你|想你了|撒娇|好甜|想陪你", re.I)),
    ("intimacy", re.compile(r"亲一口|亲一下|牵手|约会|一起睡|想抱你|想亲你|见面抱|见到你抱", re.I)),
]
_MORAL = re.compile(r"谢谢你|谢谢|感谢|辛苦了|对不起|抱歉|我错了|理解你|尊重|相信我|信任|靠谱|我负责|我会|答应你|保证|承诺|心疼|照顾|体谅|辛苦|别太累|注意休息|你真好|你很好|有你在|很踏实", re.I)
_AFFECTION = re.compile(r"宝贝|老公|老婆|亲爱的|爱你|想你|想你了|抱抱|亲亲|么么|小可爱|乖乖|媳妇", re.I)
_CONFLICT = re.compile(r"生气|愤怒|吵架|争吵|无语|失望|冷漠|冷战|分手|离婚|拉黑|删除|绝交|恨你|活该|受够|滚|闭嘴|恶心|敷衍|骗子|撒谎|背叛|都怪你|你总是|凭什么|烦不烦|够了|有病|傻逼|废物|差劲|不靠谱|别联系|不想理|呵呵", re.I)


def _sat(x: float, k: float) -> float:
    if x <= 0:
        return 0.0
    return 100.0 * (1.0 - math.exp(-x / k))


def ensure_dimension_schema(conn) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS person_dimension_monthly (
            person_id TEXT NOT NULL, ym TEXT NOT NULL,
            msgs INTEGER NOT NULL DEFAULT 0, me_msgs INTEGER NOT NULL DEFAULT 0,
            other_msgs INTEGER NOT NULL DEFAULT 0, text_msgs INTEGER NOT NULL DEFAULT 0,
            active_days INTEGER NOT NULL DEFAULT 0,
            event_hits INTEGER NOT NULL DEFAULT 0, event_me INTEGER NOT NULL DEFAULT 0, event_other INTEGER NOT NULL DEFAULT 0,
            interest_hits INTEGER NOT NULL DEFAULT 0, interest_me INTEGER NOT NULL DEFAULT 0, interest_other INTEGER NOT NULL DEFAULT 0, interest_mask INTEGER NOT NULL DEFAULT 0,
            support_hits INTEGER NOT NULL DEFAULT 0, support_me INTEGER NOT NULL DEFAULT 0, support_other INTEGER NOT NULL DEFAULT 0,
            value_hits INTEGER NOT NULL DEFAULT 0, value_me INTEGER NOT NULL DEFAULT 0, value_other INTEGER NOT NULL DEFAULT 0,
            romance_hits INTEGER NOT NULL DEFAULT 0, romance_me INTEGER NOT NULL DEFAULT 0, romance_other INTEGER NOT NULL DEFAULT 0, romance_mask INTEGER NOT NULL DEFAULT 0,
            moral_hits INTEGER NOT NULL DEFAULT 0, moral_me INTEGER NOT NULL DEFAULT 0, moral_other INTEGER NOT NULL DEFAULT 0,
            conflict_hits INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (person_id, ym)
        );
        CREATE INDEX IF NOT EXISTS pdm_ym_idx ON person_dimension_monthly(ym);
        CREATE TABLE IF NOT EXISTS person_dimension_evidence (
            person_id TEXT NOT NULL, dim TEXT NOT NULL, ts INTEGER NOT NULL,
            sender TEXT NOT NULL DEFAULT '', snippet TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (person_id, dim, ts)
        );
        CREATE TABLE IF NOT EXISTS dimension_snapshots (
            person_id TEXT NOT NULL, period TEXT NOT NULL, as_of INTEGER NOT NULL DEFAULT 0,
            has_data INTEGER NOT NULL DEFAULT 0,
            experience REAL NOT NULL DEFAULT 0, interests REAL NOT NULL DEFAULT 0,
            support REAL NOT NULL DEFAULT 0, values_score REAL NOT NULL DEFAULT 0,
            friendship_total REAL NOT NULL DEFAULT 0,
            physical REAL NOT NULL DEFAULT 0, moral REAL NOT NULL DEFAULT 0,
            love_total REAL NOT NULL DEFAULT 0,
            confidence TEXT NOT NULL DEFAULT 'low',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (person_id, period)
        );
        CREATE INDEX IF NOT EXISTS ds_period_idx ON dimension_snapshots(period);
        CREATE TABLE IF NOT EXISTS person_affection_monthly (
            person_id TEXT NOT NULL, ym TEXT NOT NULL, hits INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (person_id, ym)
        );
        CREATE TABLE IF NOT EXISTS person_affection_daily (
            person_id TEXT NOT NULL, day TEXT NOT NULL, hits INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (person_id, day)
        );
        """
    )


def _quarter_of(ym: str) -> str:
    y = int(ym[:4]); m = int(ym[5:7]); q = (m - 1) // 3 + 1
    return f"{y:04d}-Q{q}"


def _quarter_months(period: str) -> list[str]:
    y, q = period.split("-Q"); y = int(y); q = int(q)
    return [f"{y:04d}-{m:02d}" for m in ((q - 1) * 3 + 1, (q - 1) * 3 + 2, (q - 1) * 3 + 3)]


def _current_period(now: float | None = None) -> str:
    return _quarter_of(time.strftime("%Y-%m", time.localtime(now or time.time())))


def _romance_counts(txt: str) -> tuple[int, int]:
    """Only called by on-demand love calculation; never by the default friendship scan."""
    hits = 0
    mask = 0
    for i, (_, pat) in enumerate(_ROMANCE):
        k = len(pat.findall(txt))
        if k:
            hits += k
            mask |= (1 << i)
    return hits, mask


def _clear_love_cache(people_conn, person_ids: set[str] | None = None) -> None:
    try:
        if person_ids is None:
            people_conn.execute("DELETE FROM meta WHERE key LIKE 'love_cache:%'")
        else:
            for pid in person_ids:
                people_conn.execute("DELETE FROM meta WHERE key=?", ("love_cache:" + str(pid),))
    except Exception:
        pass


def scan_private_dimensions(people_conn, assets_conn, person_ids: set[str] | None = None,
                            include_love: bool = False) -> dict[str, Any]:
    """Single read-only scan of private messages -> monthly dimension aggregates.

    Default (`include_love=False`) only computes the four friendship dimensions.
    The romance word list and love dimensions are deliberately NOT evaluated; love
    is computed on demand for one person via `ensure_love_profile(..., include_love=1)`.
    """
    t0 = time.time()
    ensure_dimension_schema(people_conn)
    # map private chat ids to person ids (only persons with private chats)
    chat_to_pid: dict[str, str] = {}
    for r in people_conn.execute("SELECT id,chat_id FROM persons WHERE chat_id IS NOT NULL AND chat_id != ''"):
        cid = str(r["chat_id"])
        if not cid.endswith("@chatroom"):
            chat_to_pid[cid] = str(r["id"])
    rows_by: dict[tuple[str, str], list[Any]] = {}
    active_days: dict[tuple[str, str], set[str]] = defaultdict(set)
    evidence: dict[tuple[str, str], list[tuple[int, str, str]]] = defaultdict(list)
    aff_monthly: dict[tuple[str, str], int] = defaultdict(int)
    aff_daily: dict[tuple[str, str], int] = defaultdict(int)

    def add_ev(pid: str, dim: str, ts: int, who: str, txt: str) -> None:
        arr = evidence[(pid, dim)]
        snip = txt[:80]
        if len(arr) < 3:
            arr.append((ts, who, snip))
        else:
            arr.sort()
            if ts >= arr[0][0]:
                arr[0] = (ts, who, snip)
        arr.sort()

    def row_for(pid: str, ym: str) -> list[Any]:
        k = (pid, ym)
        row = rows_by.get(k)
        if row is None:
            row = [0] * len(_COLS)
            rows_by[k] = row
        return row

    cur = assets_conn.execute("SELECT chat_id,is_sender,create_time,content,base_type FROM messages WHERE chat_id NOT LIKE '%@chatroom'")
    for chat_id, is_sender, ts_raw, content, base_type in cur:
        pid = chat_to_pid.get(str(chat_id))
        if not pid or (person_ids is not None and pid not in person_ids):
            continue
        ts = int(ts_raw or 0)
        if not ts:
            continue
        ym = time.strftime("%Y-%m", time.localtime(ts))
        day = time.strftime("%Y-%m-%d", time.localtime(ts))
        row = row_for(pid, ym)
        me = 1 if is_sender else 0
        row[0] += 1
        row[1 if me else 2] += 1   # me_msgs / other_msgs
        active_days[(pid, ym)].add(day)
        if int(base_type or 0) != 1 or not content:
            continue
        txt = content.decode("utf-8", "replace") if isinstance(content, (bytes, bytearray)) else str(content)
        txt = re.sub(r"\s+", " ", txt).strip()
        if not txt:
            continue
        row[3] += 1  # text_msgs
        ah = len(_AFFECTION.findall(txt))
        if ah:
            aff_monthly[(pid, ym)] += ah
            aff_daily[(pid, day)] += ah
        who = "我" if me else "TA"
        # event
        n = len(_EVENT.findall(txt))
        if n:
            row[5] += n; row[6 if me else 7] += n
            add_ev(pid, "experience", ts, who, txt)
        # interests
        cats = 0; hits = 0
        for i, (_, pat) in enumerate(_INTEREST_CATS):
            k = len(pat.findall(txt))
            if k:
                hits += k; cats |= (1 << i)
        if hits:
            row[8] += hits; row[9 if me else 10] += hits; row[11] |= cats
            add_ev(pid, "interests", ts, who, txt)
        # support
        n = len(_SUPPORT.findall(txt))
        if n:
            row[12] += n; row[13 if me else 14] += n
            add_ev(pid, "support", ts, who, txt)
        # values
        n = len(_VALUE.findall(txt))
        if n:
            row[15] += n; row[16 if me else 17] += n
            add_ev(pid, "values", ts, who, txt)
        if include_love:
            # Opt-in only (tests/diagnostic); production default and on-demand path use scan_love_dimensions.
            rh, rmask = _romance_counts(txt)
            if rh:
                row[18] += rh; row[19 if me else 20] += rh; row[21] |= rmask
                add_ev(pid, "physical", ts, who, txt)
            n = len(_MORAL.findall(txt))
            if n:
                row[22] += n; row[23 if me else 24] += n
                add_ev(pid, "moral", ts, who, txt)
            n = len(_CONFLICT.findall(txt))
            if n:
                row[25] += n

    # active days
    for (pid, ym), days in active_days.items():
        row_for(pid, ym)[4] = len(days)
    # write monthly rows
    if person_ids is None:
        people_conn.execute("DELETE FROM person_dimension_monthly")
        people_conn.execute("DELETE FROM person_dimension_evidence")
    else:
        qs = ",".join("?" for _ in person_ids)
        if qs:
            people_conn.execute(f"DELETE FROM person_dimension_monthly WHERE person_id IN ({qs})", list(person_ids))
            people_conn.execute(f"DELETE FROM person_dimension_evidence WHERE person_id IN ({qs})", list(person_ids))
    people_conn.executemany(
        "INSERT OR REPLACE INTO person_dimension_monthly(person_id,ym," + ",".join(_COLS) + ") VALUES(" +
        ",".join("?" for _ in range(len(_COLS) + 2)) + ")",
        [(pid, ym, *row) for (pid, ym), row in rows_by.items()],
    )
    # Window-local petname/affection aggregates (used by relation index + love density).
    if person_ids is None:
        people_conn.execute("DELETE FROM person_affection_monthly")
        people_conn.execute("DELETE FROM person_affection_daily")
    else:
        qs = ",".join("?" for _ in person_ids)
        if qs:
            people_conn.execute(f"DELETE FROM person_affection_monthly WHERE person_id IN ({qs})", list(person_ids))
            people_conn.execute(f"DELETE FROM person_affection_daily WHERE person_id IN ({qs})", list(person_ids))
    if aff_monthly:
        people_conn.executemany(
            "INSERT OR REPLACE INTO person_affection_monthly(person_id,ym,hits) VALUES(?,?,?)",
            [(pid, ym, int(n)) for (pid, ym), n in aff_monthly.items()])
    if aff_daily:
        people_conn.executemany(
            "INSERT OR REPLACE INTO person_affection_daily(person_id,day,hits) VALUES(?,?,?)",
            [(pid, day, int(n)) for (pid, day), n in aff_daily.items()])
    ev_rows = []
    for (pid, dim), arr in evidence.items():
        for ts, who, snip in arr[-3:]:
            ev_rows.append((pid, dim, int(ts), who, snip))
    if ev_rows:
        people_conn.executemany("INSERT OR REPLACE INTO person_dimension_evidence(person_id,dim,ts,sender,snippet) VALUES(?,?,?,?,?)", ev_rows)
    if not include_love:
        _clear_love_cache(people_conn, person_ids)
    people_conn.commit()
    return {"monthly_rows": len(rows_by), "evidence": len(ev_rows), "seconds": round(time.time() - t0, 2),
            "love_scanned": bool(include_love)}


def compute_dimension_scores(m: Mapping[str, Any], group_dialogue: float = 0.0, work_ratio: float = 0.0,
                              friend_gate: float = 60.0, include_love: bool = False) -> dict[str, Any]:
    """Friendship 4-dim score; love 3-dim is computed only when include_love=True.

    The default (`include_love=False`) never reads romance/moral/conflict metrics and
    never returns physical/moral/love_* keys.
    """
    msgs = float(m.get("msgs", 0) or 0)
    me_msgs = float(m.get("me_msgs", 0) or 0)
    other_msgs = float(m.get("other_msgs", 0) or 0)
    text = float(m.get("text_msgs", 0) or 0)
    days = float(m.get("active_days", 0) or 0)
    balance = (2.0 * min(me_msgs, other_msgs) / msgs) if msgs > 0 else 0.0
    event = float(m.get("event_hits", 0) or 0)
    interest = float(m.get("interest_hits", 0) or 0)
    interest_cats = int(m.get("interest_mask", 0) or 0).bit_count()
    interest_me = float(m.get("interest_me", 0) or 0); interest_other = float(m.get("interest_other", 0) or 0)
    support = float(m.get("support_hits", 0) or 0)
    sup_me = float(m.get("support_me", 0) or 0); sup_other = float(m.get("support_other", 0) or 0)
    value = float(m.get("value_hits", 0) or 0)

    if text <= 0 and msgs <= 0 and group_dialogue <= 0:
        z = {"experience": 0, "interests": 0, "support": 0, "values_score": 0, "friendship_total": 0,
             "confidence": "low", "has_data": 0}
        if include_love:
            z.update({"physical": 0, "moral": 0, "love_total": 0, "physical_confirmed": 0,
                      "moral_confirmed": 0, "love_eligible": 0, "love_state": "none"})
        return z

    exp = (0.35 * _sat(msgs + 2.0 * group_dialogue, 60.0) + 0.20 * _sat(days, 18.0) + 0.45 * _sat(event, 12.0))
    inter = (0.55 * _sat(interest, 20.0) + 0.25 * _sat(interest_cats, 4.0)
             + 0.20 * _sat(min(interest_me, interest_other) * 2.0 if interest_me and interest_other else interest * 0.25, 10.0))
    sup_recip = (min(sup_me, sup_other) / max(1.0, max(sup_me, sup_other))) if (sup_me or sup_other) else 0.0
    sup = (0.45 * _sat(support, 12.0) + 0.20 * sup_recip * 100.0
           + 0.20 * _sat(msgs, 80.0) * (0.5 + 0.5 * balance) + 0.15 * _sat(days, 20.0))
    val = (0.55 * _sat(value, 12.0) + 0.25 * _sat(msgs, 100.0) + 0.20 * balance * 100.0)
    def clamp(v): return max(0.0, min(100.0, v))
    # Work/service-heavy chats are weaker evidence of friendship depth; a
    # one-sided incoming stream (no reply from me) is much weaker still.
    friendly = 1.0 - 0.50 * min(1.0, max(0.0, work_ratio) / 0.40)
    mutual = 0.30 + 0.70 * balance if msgs > 0 else 0.30
    out: dict[str, Any] = {
        "experience": round(clamp(exp * friendly * mutual)),
        "interests": round(clamp(inter * friendly * mutual)),
        "support": round(clamp(sup * friendly * mutual)),
        "values_score": round(clamp(val * friendly * mutual)),
    }
    out["friendship_total"] = round(0.25 * out["experience"] + 0.20 * out["interests"] + 0.30 * out["support"] + 0.25 * out["values_score"])
    total_hits = event + interest + support + value
    if include_love:
        romance = float(m.get("romance_hits", 0) or 0)
        romance_cats = int(m.get("romance_mask", 0) or 0).bit_count()
        moral = float(m.get("moral_hits", 0) or 0)
        conflict = float(m.get("conflict_hits", 0) or 0)
        aff = float(m.get("affection_hits", 0) or 0)
        romance_eff = float(romance) + 0.5 * aff
        romance_density = (romance_eff / max(1.0, msgs)) * 100.0
        physical_raw = (
            0.42 * _sat(romance_eff, 12.0)
            + 0.28 * _sat(romance_density, 8.0)
            + 0.20 * _sat(romance_cats, 3.0)
            + 0.10 * _sat(msgs, 100.0)
        ) if romance_eff > 0 else 0.0
        out["physical"] = round(clamp(physical_raw * mutual))
        # moral/character safety: trust/politeness evidence minus repeated hostility
        # (relative conflict rate, so close-friend banter is not treated as immoral)
        text_n = max(1.0, text)
        conf_pen = 48.0 * min(1.0, (conflict / text_n) / 0.08)
        moral_score = (46.0 + 0.35 * _sat(moral, 15.0) + 0.14 * balance * 100.0 - conf_pen)
        out["moral"] = round(clamp(moral_score * (0.35 + 0.65 * balance) if msgs > 0 else moral_score * 0.35))
        love_raw = 0.38 * out["physical"] + 0.22 * out["moral"] + 0.40 * out["friendship_total"]
        # Stable love must stand on friendship: if friendship is below the gate,
        # love is not eligible (displayed as 未达标 / no love index).
        # Confirm love requires BOTH (a) friendship passing the gate, AND (b) real
        # evidence of physical/romantic attraction OR moral/character evidence.
        conf_ratio = (conflict / max(1.0, text)) if text > 0 else 0.0
        physical_confirmed = 1 if (romance >= 10 and romance_cats >= 2 and out["physical"] >= 30) else 0
        moral_confirmed = 1 if (moral >= 5 and conf_ratio <= 0.05 and moral_score >= 50 and balance >= 0.40) else 0
        friend_ok = 1 if out["friendship_total"] >= float(friend_gate) else 0
        out["physical_confirmed"] = physical_confirmed
        out["moral_confirmed"] = moral_confirmed
        out["love_eligible"] = 1 if (friend_ok and (physical_confirmed or moral_confirmed)) else 0
        out["love_state"] = "ok" if out["love_eligible"] else "none"
        out["love_total"] = round(love_raw) if out["love_eligible"] else 0
        total_hits += romance + moral
    out["confidence"] = "high" if (text >= 100 and total_hits >= 15) else ("medium" if (text >= 20 or group_dialogue >= 5) else "low")
    out["has_data"] = 1 if (msgs > 0 or text > 0 or group_dialogue > 0) else 0
    return out


def ensure_dimension_snapshots(people_conn, rebuild: bool = False, friend_gate: float = 60.0,
                               include_love: bool = False, only_pid: str | None = None) -> int:
    """Backfill/update quarterly snapshots from monthly aggregates.

    Default (`include_love=False`) writes friendship fields only; love columns stay 0
    and metrics_json carries no love flags. On-demand love uses include_love=True,
    only_pid=<person> and monthly rows populated by scan_love_dimensions().
    """
    ensure_dimension_schema(people_conn)
    t0 = time.time()
    if not include_love:
        _clear_love_cache(people_conn, {only_pid} if only_pid is not None else None)
    if rebuild and only_pid is None:
        people_conn.execute("DELETE FROM dimension_snapshots")
    if only_pid is not None:
        people_conn.execute("DELETE FROM dimension_snapshots WHERE person_id=?", (only_pid,))
    # monthly metrics per person
    by_person: dict[str, dict[str, list[int]]] = defaultdict(dict)
    if only_pid is None:
        rows_iter = people_conn.execute("SELECT * FROM person_dimension_monthly")
    else:
        rows_iter = people_conn.execute("SELECT * FROM person_dimension_monthly WHERE person_id=?", (only_pid,))
    for r in rows_iter:
        pid = str(r["person_id"]); ym = str(r["ym"])
        by_person[pid][ym] = [int(r[c] or 0) for c in _COLS]
    # work/text ratio per person-month from emotion table (updated every refresh)
    work_ratio_by: dict[tuple[str, str], tuple[int, int]] = {}
    try:
        if only_pid is None:
            wr_iter = people_conn.execute("SELECT person_id,ym,SUM(total) t,SUM(work) w FROM person_emotion_monthly GROUP BY person_id,ym")
        else:
            wr_iter = people_conn.execute("SELECT person_id,ym,SUM(total) t,SUM(work) w FROM person_emotion_monthly WHERE person_id=? GROUP BY person_id,ym", (only_pid,))
        for r in wr_iter:
            work_ratio_by[(str(r["person_id"]), str(r["ym"]))] = (int(r["t"] or 0), int(r["w"] or 0))
    except Exception:
        pass
    # group dialogue weight per person-month
    group: dict[tuple[str, str], float] = defaultdict(float)
    sel = people_conn.execute("SELECT id FROM persons WHERE is_self=1 LIMIT 1").fetchone()
    self_id = str(sel["id"]) if sel else "me"
    for r in people_conn.execute("SELECT src,dst,ym,weight FROM group_pair_monthly WHERE src=? OR dst=?", (self_id, self_id)):
        other = str(r["dst"]) if str(r["src"]) == self_id else str(r["src"])
        if only_pid is not None and other != only_pid:
            continue
        group[(other, str(r["ym"]))] += float(r["weight"] or 0)
    first_ym: dict[str, str] = {}
    for pid, months in by_person.items():
        for ym, row in months.items():
            if row[0] > 0:
                if pid not in first_ym or ym < first_ym[pid]: first_ym[pid] = ym
    for (pid, ym), w in group.items():
        if w > 0:
            if pid not in first_ym or ym < first_ym[pid]: first_ym[pid] = ym
    cur_period = _current_period()
    snap_rows = []
    now = int(time.time())
    for pid, first in first_ym.items():
        p_start = _quarter_of(first)
        y0, q0 = map(int, p_start.split("-Q")); y1, q1 = map(int, cur_period.split("-Q"))
        cur_idx = y0 * 4 + q0 - 1; end_idx = y1 * 4 + q1 - 1
        for qi in range(cur_idx, end_idx + 1):
            y = qi // 4; q = qi % 4 + 1; period = f"{y:04d}-Q{q}"
            months: list[str] = []
            for back in (3, 2, 1, 0):  # rolling 12 months ending at the quarter
                b = qi - back; months.extend(_quarter_months(f"{b // 4:04d}-Q{b % 4 + 1}"))
            agg = [0] * len(_COLS)
            has = False; wt = ww = 0
            for ym in months:
                row = by_person.get(pid, {}).get(ym)
                if row:
                    for i, v in enumerate(row):
                        if i == 11 or i == 21:
                            agg[i] |= int(v or 0)
                        else:
                            agg[i] += int(v or 0)
                    if row[0] > 0 or row[3] > 0: has = True
                tr = work_ratio_by.get((pid, ym))
                if tr:
                    wt += tr[0]; ww += tr[1]
            gd = sum(group.get((pid, ym), 0.0) for ym in months)
            if gd > 0: has = True
            if not has:
                continue
            mdict = dict(zip(_COLS, agg))
            wr = (ww / wt) if wt > 0 else 0.0
            sc = compute_dimension_scores(mdict, gd, wr, friend_gate, include_love=include_love)
            mdict["work_ratio"] = round(wr, 4)
            if include_love:
                physical = sc.get("physical", 0)
                moral = sc.get("moral", 0)
                love_total = sc.get("love_total", 0)
                mdict["love_eligible"] = sc.get("love_eligible", 0)
                mdict["physical_confirmed"] = sc.get("physical_confirmed", 0)
                mdict["moral_confirmed"] = sc.get("moral_confirmed", 0)
                mdict["love_state"] = sc.get("love_state", "none")
            else:
                physical = moral = love_total = 0
            snap_rows.append((pid, period, now, sc["has_data"], sc["experience"], sc["interests"], sc["support"],
                              sc["values_score"], sc["friendship_total"], physical, moral, love_total,
                              sc["confidence"], json.dumps(mdict, ensure_ascii=False), now))
    if snap_rows:
        people_conn.executemany(
            "INSERT OR REPLACE INTO dimension_snapshots(person_id,period,as_of,has_data,experience,interests,support,values_score,"
            "friendship_total,physical,moral,love_total,confidence,metrics_json,created_at) VALUES(" +
            ",".join("?" for _ in range(15)) + ")", snap_rows)
    people_conn.commit()
    return len(snap_rows)


def _dim_months_ending(now_ym: str, count: int) -> list[str]:
    try:
        y, m = int(now_ym[:4]), int(now_ym[5:7])
    except Exception:
        y, m = int(time.strftime("%Y")), int(time.strftime("%m"))
    out: list[str] = []
    for _ in range(max(1, int(count))):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m <= 0:
            m = 12; y -= 1
    return list(reversed(out))


def _dim_build_profile_points(conn, pid: str, window: str, friend_gate: float,
                              include_love: bool) -> tuple[list[dict[str, Any]], str, str, str]:
    """Build window-scoped dimension points from monthly aggregates (read-only)."""
    rows = conn.execute("SELECT * FROM person_dimension_monthly WHERE person_id=? ORDER BY ym", (pid,)).fetchall()
    by_ym: dict[str, dict[str, int]] = {}
    for r in rows:
        d = {k: int(r[k] or 0) for k in _COLS}
        # Affection hits are stored separately (and romance/moral are in monthly when love scan ran).
        by_ym[str(r["ym"])] = d
    now_ts = time.time()
    now_ym = time.strftime("%Y-%m", time.localtime(now_ts))
    mode = str(window or "12m")
    unit = "month"
    segments: list[tuple[str, list[str], str]] = []  # (period, months, label)
    if mode == "all":
        unit = "year"
        years = sorted({ym[:4] for ym in by_ym if ym[:4].isdigit()})
        if not years:
            years = [now_ym[:4]]
        for y in years:
            months = [ym for ym in by_ym if ym.startswith(y + "-")]
            segments.append((y, months, y))
    elif mode == "1m":
        segments = [(now_ym, [now_ym], f"{int(now_ym[5:7])}月")]
    elif mode in ("3m", "6m", "12m"):
        n = {"3m": 3, "6m": 6, "12m": 12}[mode]
        for ym in _dim_months_ending(now_ym, n):
            segments.append((ym, [ym], f"{int(ym[5:7])}月"))
    else:
        unit = "quarter"
        qmap = {"2y": 8, "3y": 12, "5y": 20}
        nq = qmap.get(mode, 8)
        # current quarter index
        cy, cm = int(now_ym[:4]), int(now_ym[5:7])
        cur_q = cy * 4 + (cm - 1) // 3
        for qi in range(cur_q - nq + 1, cur_q + 1):
            y, q0 = qi // 4, qi % 4
            period = f"{y:04d}-Q{q0 + 1}"
            months = [f"{y:04d}-{m:02d}" for m in range(q0 * 3 + 1, q0 * 3 + 4)]
            segments.append((period, months, period))
    # group dialogue per month and work ratio per month
    group: dict[str, float] = defaultdict(float)
    sel = conn.execute("SELECT id FROM persons WHERE is_self=1 LIMIT 1").fetchone()
    self_id = str(sel["id"]) if sel else None
    if self_id:
        for r in conn.execute(
            "SELECT ym,weight FROM group_pair_monthly WHERE (src=? AND dst=?) OR (src=? AND dst=?)",
            (self_id, pid, pid, self_id)):
            group[str(r["ym"])] += float(r["weight"] or 0)
    work: dict[str, tuple[int, int]] = {}
    try:
        for r in conn.execute("SELECT ym,SUM(total) t,SUM(work) w FROM person_emotion_monthly WHERE person_id=? GROUP BY ym", (pid,)):
            work[str(r["ym"])] = (int(r["t"] or 0), int(r["w"] or 0))
    except Exception:
        pass
    aff_by_ym: dict[str, int] = {}
    try:
        for r in conn.execute("SELECT ym,hits FROM person_affection_monthly WHERE person_id=?", (pid,)):
            aff_by_ym[str(r["ym"])] = int(r["hits"] or 0)
    except Exception:
        pass
    points: list[dict[str, Any]] = []
    for period, months, label in segments:
        agg = {c: 0 for c in _COLS}
        has = False
        wt = ww = 0
        gd = 0.0
        aff = 0
        for ym in months:
            row = by_ym.get(ym)
            if row:
                for c in _COLS:
                    v = row.get(c, 0)
                    if c in ("interest_mask", "romance_mask"):
                        agg[c] |= int(v or 0)
                    else:
                        agg[c] += int(v or 0)
                if row.get("msgs", 0) > 0 or row.get("text_msgs", 0) > 0:
                    has = True
            gd += group.get(ym, 0.0)
            tr = work.get(ym)
            if tr:
                wt += tr[0]; ww += tr[1]
            aff += aff_by_ym.get(ym, 0)
        if gd > 0:
            has = True
        if not has and period and months:
            # keep gap points (has_data=false) for charts; no fabricated scores.
            points.append({"period": period, "label": label, "unit": unit, "has_data": False})
            continue
        if not has:
            continue
        agg["affection_hits"] = aff
        wr = (ww / wt) if wt > 0 else 0.0
        sc = compute_dimension_scores(agg, gd, wr, friend_gate, include_love=include_love)
        pt: dict[str, Any] = {
            "period": period, "label": label, "unit": unit, "has_data": bool(sc.get("has_data", 0)),
            "experience": sc.get("experience", 0), "interests": sc.get("interests", 0),
            "support": sc.get("support", 0), "values_score": sc.get("values_score", 0),
            "friendship_total": sc.get("friendship_total", 0),
            "confidence": sc.get("confidence", "low"),
        }
        if include_love:
            pt.update({
                "physical": sc.get("physical", 0), "moral": sc.get("moral", 0),
                "love_total": sc.get("love_total", 0),
                "physical_confirmed": int(sc.get("physical_confirmed", 0) or 0),
                "moral_confirmed": int(sc.get("moral_confirmed", 0) or 0),
                "love_eligible": int(sc.get("love_eligible", 0) or 0),
                "love_state": "ok" if sc.get("love_eligible") else "none",
                "romance_hits": int(agg.get("romance_hits", 0) or 0),
                "affection_hits": int(aff),
            })
        points.append(pt)
    latest = next((p for p in reversed(points) if p.get("has_data")), None)
    window_labels = {"1m": "近 1 个月", "3m": "近 3 个月", "6m": "近 6 个月", "12m": "近 12 个月",
                     "2y": "近 2 年", "3y": "近 3 年", "5y": "近 5 年", "all": "全部"}
    return points, str(latest.get("period") if latest else (points[-1]["period"] if points else "")), window_labels.get(mode, mode), unit


def get_dimension_profile(people_conn, pid: str, limit: int = 12, friend_gate: float = 60.0,
                          include_love: bool = False, window: str = "12m") -> dict[str, Any]:
    """Return dimensions for one person scoped to the global observation window.

    Default response has no love fields/evidence; love is computed on demand only.
    Trend granularity follows the window (month / quarter / year) and is built from
    monthly keyword aggregates, never a fixed rolling-12m quarter series.
    """
    ensure_dimension_schema(people_conn)
    trend, period, window_label, unit = _dim_build_profile_points(
        people_conn, pid, window, friend_gate, include_love)
    latest = next((p for p in reversed(trend) if p.get("has_data")), None)
    if latest is not None:
        latest = {k: v for k, v in latest.items() if not (k.startswith("romance") or k == "affection_hits")}
    # Evidence: recent snippets per dimension (kept from local evidence table)
    evidence = []
    if latest:
        dims = list(DIMS_FRIEND) + ([("physical", ""), ("moral", "")] if include_love else [])
        for dim, _label in dims:
            ev = people_conn.execute(
                "SELECT ts,sender,snippet FROM person_dimension_evidence WHERE person_id=? AND dim=? ORDER BY ts DESC LIMIT 2",
                (pid, dim)).fetchall()
            for e in ev:
                evidence.append({"dim": dim, "ts": int(e["ts"]), "sender": e["sender"], "snippet": e["snippet"]})
    return {
        "period": period, "latest": latest, "trend": trend[-max(1, int(limit or 12) * (4 if unit == "quarter" else 1)):],
        "evidence": evidence, "window": window, "window_label": window_label, "unit": unit,
    }

def scan_love_dimensions(people_conn, assets_conn, person_id: str) -> dict[str, Any]:
    """On-demand love metrics for ONE person only; called only when include_love=1."""
    ensure_dimension_schema(people_conn)
    row = people_conn.execute("SELECT chat_id FROM persons WHERE id=?", (str(person_id),)).fetchone()
    chat_id = str(row["chat_id"] or "") if row else ""
    if not chat_id or chat_id.endswith("@chatroom"):
        people_conn.execute(
            "UPDATE person_dimension_monthly SET romance_hits=0,romance_me=0,romance_other=0,romance_mask=0,"
            "moral_hits=0,moral_me=0,moral_other=0,conflict_hits=0 WHERE person_id=?", (str(person_id),))
        people_conn.execute("DELETE FROM person_dimension_evidence WHERE person_id=? AND dim IN ('physical','moral')", (str(person_id),))
        people_conn.commit()
        return {"months": 0, "updated_months": 0, "romance_hits": 0, "moral_hits": 0, "conflict_hits": 0}
    people_conn.execute(
        "UPDATE person_dimension_monthly SET romance_hits=0,romance_me=0,romance_other=0,romance_mask=0,"
        "moral_hits=0,moral_me=0,moral_other=0,conflict_hits=0 WHERE person_id=?", (str(person_id),))
    people_conn.execute("DELETE FROM person_dimension_evidence WHERE person_id=? AND dim IN ('physical','moral')", (str(person_id),))
    agg: dict[str, list[int]] = {}
    ev: dict[str, list[tuple[int, str, str]]] = {"physical": [], "moral": []}

    def add_ev(dim: str, ts: int, who: str, snip: str) -> None:
        arr = ev[dim]
        if len(arr) < 3:
            arr.append((ts, who, snip))
        else:
            arr.sort()
            if ts >= arr[0][0]:
                arr[0] = (ts, who, snip)
        arr.sort()

    scanned = 0
    # 3.3.4 performance hotfix: bound a single huge chat scan to the latest
    # LOVE_SCAN_LIMIT messages; normal chats (<= limit) are exact and cached by
    # the per-chat fingerprint so repeated/window requests are instant.
    sql = ("SELECT is_sender,create_time,content FROM messages {index}WHERE chat_id=? AND base_type=1 "
           "AND content IS NOT NULL AND create_time IS NOT NULL ORDER BY create_time DESC LIMIT ?")
    try:
        # Prefer the (chat_id, create_time) index so the limit is newest-N without a temp sort.
        cur = assets_conn.execute(sql.format(index="INDEXED BY messages_chat_time_idx "),
                                  (chat_id, int(LOVE_SCAN_LIMIT)))
        rows_iter = cur
    except sqlite3.Error:
        cur = assets_conn.execute(sql.format(index=""), (chat_id, int(LOVE_SCAN_LIMIT)))
        rows_iter = cur
    limited = False
    for is_sender, ts_raw, content in rows_iter:
        scanned += 1
        ts = int(ts_raw or 0)
        if not ts:
            continue
        ym = time.strftime("%Y-%m", time.localtime(ts))
        me = 1 if is_sender else 0
        txt = content.decode("utf-8", "replace") if isinstance(content, (bytes, bytearray)) else str(content)
        txt = re.sub(r"\s+", " ", txt).strip()
        if not txt:
            continue
        arr = agg.setdefault(ym, [0, 0, 0, 0, 0, 0, 0, 0])
        rh, rmask = _romance_counts(txt)
        if rh:
            arr[0] += rh; arr[1 if me else 2] += rh; arr[3] |= rmask
            add_ev("physical", ts, "我" if me else "TA", txt[:80])
        mh = len(_MORAL.findall(txt))
        if mh:
            arr[4] += mh; arr[5 if me else 6] += mh
            add_ev("moral", ts, "我" if me else "TA", txt[:80])
        ch = len(_CONFLICT.findall(txt))
        if ch:
            arr[7] += ch
    updated = 0
    for ym, vals in agg.items():
        cur2 = people_conn.execute(
            "UPDATE person_dimension_monthly SET romance_hits=?,romance_me=?,romance_other=?,romance_mask=?,"
            "moral_hits=?,moral_me=?,moral_other=?,conflict_hits=? WHERE person_id=? AND ym=?",
            (*vals, str(person_id), ym))
        updated += cur2.rowcount
    for dim, arr in ev.items():
        for ts, who, snip in arr[-3:]:
            people_conn.execute(
                "INSERT OR REPLACE INTO person_dimension_evidence(person_id,dim,ts,sender,snippet) VALUES(?,?,?,?,?)",
                (str(person_id), dim, int(ts), who, snip))
    people_conn.commit()
    return {"months": len(agg), "updated_months": updated,
            "romance_hits": sum(v[0] for v in agg.values()),
            "moral_hits": sum(v[4] for v in agg.values()),
            "conflict_hits": sum(v[7] for v in agg.values()),
            "scanned_messages": scanned, "scan_limit": int(LOVE_SCAN_LIMIT),
            "limited": bool(scanned >= int(LOVE_SCAN_LIMIT))}


_LOVE_LOCKS_LOCK = threading.Lock()
_LOVE_LOCKS: dict[tuple[str, str], threading.Lock] = {}


def _love_lock_for(assets_db: Any, person_id: str) -> threading.Lock:
    key = (str(assets_db), str(person_id))
    with _LOVE_LOCKS_LOCK:
        lk = _LOVE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _LOVE_LOCKS[key] = lk
        return lk


def ensure_love_profile(people_conn, assets_db: str | Path, person_id: str, friend_gate: float = 60.0,
                        force: bool = False) -> dict[str, Any]:
    """Single-flight on-demand love profile (cached by per-chat fingerprint)."""
    with _love_lock_for(assets_db, str(person_id)):
        return _ensure_love_profile_impl(people_conn, assets_db, person_id,
                                         friend_gate=friend_gate, force=force)


def _ensure_love_profile_impl(people_conn, assets_db: str | Path, person_id: str, friend_gate: float = 60.0,
                              force: bool = False) -> dict[str, Any]:
    """Compute and cache love dimensions on demand for one person (include_love=1)."""
    ensure_dimension_schema(people_conn)
    assets_path = Path(assets_db)
    if not assets_path.is_file():
        return {"computed": False, "cached": False, "reason": "assets_missing"}
    row = people_conn.execute("SELECT chat_id FROM persons WHERE id=?", (str(person_id),)).fetchone()
    if not row:
        return {"computed": False, "cached": False, "reason": "person_missing"}
    chat_id = str(row["chat_id"] or "")
    assets = sqlite3.connect("file:%s?mode=ro" % assets_path, uri=True, timeout=15)
    try:
        try:
            fp_row = assets.execute(
                "SELECT COUNT(*), COALESCE(MAX(create_time),0), COALESCE(MAX(local_id),0) FROM messages WHERE chat_id=?",
                (chat_id,)).fetchone()
            fingerprint = "%s:%s:%s" % (int(fp_row[0] or 0), int(fp_row[1] or 0), int(fp_row[2] or 0))
        except sqlite3.Error:
            fp_row = assets.execute(
                "SELECT COUNT(*), COALESCE(MAX(create_time),0) FROM messages WHERE chat_id=?", (chat_id,)).fetchone()
            fingerprint = "%s:%s:0" % (int(fp_row[0] or 0), int(fp_row[1] or 0))
        cache_key = "love_cache:" + str(person_id)
        meta = people_conn.execute("SELECT value FROM meta WHERE key=?", (cache_key,)).fetchone()
        if meta and not force:
            try:
                cached = json.loads(meta["value"])
                if isinstance(cached, dict) and cached.get("fingerprint") == fingerprint:
                    return {"computed": False, "cached": True, "months": cached.get("months", 0)}
            except Exception:
                pass
        has_monthly = int(people_conn.execute(
            "SELECT COUNT(*) FROM person_dimension_monthly WHERE person_id=?", (str(person_id),)).fetchone()[0])
        if not has_monthly:
            scan_private_dimensions(people_conn, assets, {str(person_id)})
        stats = scan_love_dimensions(people_conn, assets, str(person_id))
        snaps = ensure_dimension_snapshots(people_conn, rebuild=False, friend_gate=friend_gate,
                                           include_love=True, only_pid=str(person_id))
        people_conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                            (cache_key, json.dumps({"fingerprint": fingerprint, "months": stats.get("months", 0),
                                                    "snapshots": snaps, "at": int(time.time())}, ensure_ascii=False)))
        people_conn.commit()
        return {"computed": True, "cached": False, **stats, "snapshots": snaps}
    finally:
        assets.close()
