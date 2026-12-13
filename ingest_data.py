"""味方データ収集（新サイト構造対応版）

データ元: https://battlecats-db.com/unit/list/all.html
  このページには全キャラ・全形態のステータスがJSONとして埋め込まれているため、
  1回取得するだけで全データが揃います（個別ページの巡回は不要）。
出力  : nyanko_encyclopedia.json（従来と同じ形式。ally.py は無改造で動きます）

使い方:
    python ingest_data.py            # 取得して保存（既存JSONは .bak に退避）
    python ingest_data.py --verify   # 保存せず、既存JSONとの差分だけ確認
    python ingest_data.py --dump     # 取得したHTMLを debug_unit_list.html に保存
"""
import argparse
import json
import os
import re
import shutil
import sys

import scrape_common
from scrape_common import (
    fetch_html, extract_json_script, to_str_num, calc_dps, convert_traits,
)

BASE = "https://battlecats-db.com"
LIST_URL = BASE + "/unit/list/all.html"
MARKER = "data-list-status-data"
JSON_FILE = "nyanko_encyclopedia.json"


# ---------------------------------------------------------------- 本能・超本能
# 本能スロットの「能力ID」→ 表示名。
#   確認済み: サイトの特性テキストと突き合わせて意味が確定したもの
#   推定  : ID順序と他サイトの本能一覧からの推定（label末尾に「(推定)」を付けて表示）
# ここに無いIDは「本能ID○」と表示し、取得時のレポートに一覧を出します。
TALENT_NAMES = {
    # --- 妨害・攻撃系（付与される特性テキストと一致を確認）
    1: "攻撃力低下", 2: "動きを止める", 3: "動きを遅くする",
    5: "めっぽう強い", 6: "打たれ強い", 7: "超ダメージ", 8: "ふっとばす",
    10: "体力低下時の攻撃力上昇", 11: "1度だけ生き残る",
    13: "クリティカル", 14: "ゾンビキラー", 15: "バリアブレイク", 16: "お金x2(推定)",
    17: "波動", 50: "渾身の一撃", 51: "攻撃無効化（回避）", 56: "烈波",
    58: "悪魔シールド貫通", 59: "魂攻撃", 60: "呪い（特性封印）", 62: "小波動",
    63: "超生命体特効", 64: "超獣特効", 65: "小烈波(推定)", 66: "超賢者特効",
    67: "爆波", 68: "烈波カウンター",
    # --- 耐性
    18: "攻撃力低下耐性", 19: "動きを止める耐性(推定)", 20: "動きを遅くする耐性",
    21: "ふっとばす耐性", 22: "波動耐性", 30: "古代の呪い耐性", 52: "毒撃耐性", 54: "烈波耐性(推定)",
    # --- 無効
    29: "古代の呪い無効", 44: "攻撃力低下無効", 45: "動きを止める無効", 46: "動きを遅くする無効",
    47: "ふっとばす無効", 48: "波動無効", 49: "ワープ無効(推定)", 53: "毒撃無効", 55: "烈波無効",
    # --- 対象属性の追加
    33: "対象属性追加（赤い敵）(推定)", 34: "対象属性追加（浮いてる敵）(推定)", 35: "対象属性追加（黒い敵）",
    36: "対象属性追加（メタルな敵）", 37: "対象属性追加（天使）", 38: "対象属性追加（エイリアン）",
    39: "対象属性追加（ゾンビ）", 40: "対象属性追加（古代種）", 41: "対象属性追加（白い敵）",
    57: "対象属性追加（悪魔）",
    69: "爆波無効", 73: "ニャンコンボ追加",
    # --- ステータス系
    25: "生産コスト割引", 26: "再生産短縮", 27: "移動速度アップ",
    31: "基本攻撃力アップ", 32: "基本体力アップ",
    61: "攻撃間隔短縮", 71: "体力アップ＋（超本能）", 72: "生産時間減少（偶数番目の個体のみ）",
}

# 本能スロットの効果値（values / min の4要素）の意味。
# サイトの特性テキストとの照合で意味が確認できたものだけ登録（無いIDは labels=None で生値のみ保存）。
#   min    : 本能Lv1のときの値 / max_values: 最大Lvのときの値
#   ※Lvごとの途中の値は、保存した2つの値と max_level から後で補間して使う想定
PARAM_LABELS = {
    8: ["発動確率%"],
    10: ["体力減少率%（発動体力 = 100 − 値 %以下）", "攻撃力上昇%"],
    13: ["発動確率%"],
    15: ["発動確率%"],
    17: ["発動確率%", "波動Lv"],
    25: ["割引額（基本コスト値。表示コストは×1.5）"],
    27: ["移動速度の加算（ゲーム内の「移動速度」の単位）"],
    31: ["攻撃力上昇率%"],
    32: ["体力上昇率%"],
    50: ["発動確率%", "追加ダメージ倍率%（200=x2）"],
    56: ["発動確率%", "烈波Lv", "発生位置（÷4で実値）", "範囲幅（÷4で実値）"],
    58: ["発動確率%"],
    62: ["発動確率%", "小波動Lv"],
    65: ["発動確率%", "小烈波Lv", "発生位置（÷4で実値）", "範囲幅（÷4で実値）"],
    26: ["短縮時間（フレーム。÷30で秒）"],
    61: ["攻撃間隔の短縮率%"],
    71: ["体力上昇率%（基本体力アップに加算）"],
    72: ["再生産時間の短縮率%（偶数番目の個体のみ）"],
    73: [],   # ニャンコンボ追加は数値なし（min/max_values は無意味なので無視する）
}

# 各要素の単位（PARAM_LABELS と同じ並び）。"" は単位なし。
PARAM_UNITS = {
    8: ["%"], 10: ["%", "%"], 13: ["%"], 15: ["%"], 17: ["%", "Lv"],
    25: ["基本コスト値"], 26: ["F"], 27: ["移動速度"], 31: ["%"], 32: ["%"], 50: ["%", "%"],
    56: ["%", "Lv", "", ""], 58: ["%"], 61: ["%"], 62: ["%", "Lv"], 65: ["%", "Lv", "", ""],
    71: ["%"], 72: ["%"], 73: [],
}
NO_VALUE_IDS = {73}   # 数値を持たない本能（ニャンコンボ追加）

# --- 「既存の効果を強化」か「新しい効果を追加」かの判別 -------------------------
# 妨害・攻撃系の本能は、同じ能力IDでも次の3通りの意味を持つ（ユニットの初期特性によって変わる）。
#   chance_up   : 既存の効果の「発動確率」を強化する（効果値の先頭が確率の加算）
#   duration_up : 既存の効果の「効果時間」を強化する（効果値[0]=0, [1]=時間の加算）
#   new         : 持っていない効果を新たに追加する（確率・効果時間などが固定値＋Lvで増加）
# 効果値の形（確率・時間のどちらが0か）と、初期特性にその効果があるかで判別する。
EFFECT_PATTERNS = {
    1: r"攻撃力\d+％に低下", 2: r"動きを止める", 3: r"動きを遅くする", 8: r"確率でふっとばす",
    13: r"クリティカル", 15: r"バリアブレイク", 17: r"確率で(?:Lv\d+)?(?<!小)波動",
    50: r"渾身の一撃", 56: r"確率でLv\d+(?<!小)烈波", 58: r"悪魔シールド貫通",
    60: r"呪う", 62: r"確率でLv\d+小波動", 65: r"確率でLv\d+小烈波", 67: r"確率で爆波",
}
DURATION_IDS = {1, 2, 3, 60}   # 効果値[1]が効果時間（生値F）になる妨害
DURATION_LABELS = {
    "new": ["発動確率%", "効果時間（生値F）", "攻撃力の残存%（攻撃力低下のみ）"],
    "duration_up": ["（未使用）", "効果時間の加算（生値F）"],
    "chance_up": ["発動確率の加算%"],
}
DURATION_UNITS = {"new": ["%", "F", "%"], "duration_up": ["", "F"], "chance_up": ["%"]}


def classify_mode(aid, max_values, base_abilities):
    pat = EFFECT_PATTERNS.get(aid)
    if pat is None or not isinstance(max_values, list) or not max_values:
        return None
    chance = max_values[0] or 0
    dur = (max_values[1] if len(max_values) > 1 else 0) or 0
    has_base = any(re.search(pat, a) for a in base_abilities or [])
    if aid in DURATION_IDS:
        if chance == 0 and dur > 0:
            return "duration_up"
        if chance > 0 and dur > 0:
            return "new"
        if chance > 0:
            return "chance_up" if has_base else "new"
        return None
    if chance > 0:
        return "chance_up" if has_base else "new"
    return None

unknown_talent_ids = {}
skipped_slots = []   # 解釈できなかったスロット（診断用）
TALENT_POOL = None   # 本能スロットが辞書参照(数値)になっている場合の辞書
SLOT_KEYS = ["slot", "max", "ability", "min", "values", "requiredLevel"]

# --- 本能IDの意味を推定するための診断用 -------------------------------------
# 各スロットについて「その形態で、本能（超本能）を解放すると増える/変わる特性テキスト」を記録し、
# 下のキーワードとの一致率からIDの意味を推測します（レポート表示専用。保存データには影響しません）。
KEYWORDS = [
    "ふっとばす", "動きを止める", "動きを遅くする", "攻撃力低下", "小波動", "小烈波", "波動", "烈波", "爆波",
    "クリティカル", "渾身の一撃", "ゾンビキラー", "バリアブレイク", "シールド貫通", "お金x2", "1度だけ生き残る",
    "めっぽう強い", "打たれ強い", "超打たれ強い", "超ダメージ", "極ダメージ", "魔女キラー", "使徒キラー",
    "メタルキラー", "魂攻撃", "超生命体", "超獣", "超賢者", "遠方", "全方位", "連続攻撃", "攻撃力上昇",
    "無効（波動", "無効（烈波", "無効（爆波", "無効（ふっとばす", "無効（止める", "無効（遅くする",
    "無効（攻撃力低下", "無効（ワープ", "無効（古代の呪い", "無効（毒撃",
    "耐性（波動", "耐性（烈波", "耐性（ふっとばす", "耐性（動きを止める", "耐性（止める",
    "耐性（動きを遅くする", "耐性（遅くする", "耐性（攻撃力低下", "耐性（古代の呪い",
    "波動ストッパー", "烈波カウンター", "呪い", "ワープ", "渾身", "撃破時", "対 ",
]
talent_obs = {}          # id -> {'n', 'super', 'kw': Counter, 'examples': [...]}
slot_kw_total = {}       # kw -> 全スロット観測のうちそのkwが増えた回数
slot_total = [0]
_ctx = {"name": "?", "form": 0}


def _observe_slot(aid, is_super, values, mx, delta):
    from collections import Counter
    o = talent_obs.setdefault(aid, {"n": 0, "super": 0, "kw": Counter(), "examples": [], "delta_n": 0})
    o["n"] += 1
    o["super"] += 1 if is_super else 0
    joined = " ".join(delta)
    if delta:
        o["delta_n"] += 1
    slot_total[0] += 1
    for kw in KEYWORDS:
        if kw in joined:
            o["kw"][kw] += 1
            slot_kw_total[kw] = slot_kw_total.get(kw, 0) + 1
    if len(o["examples"]) < 3:
        o["examples"].append((_ctx["name"], _ctx["form"], is_super, mx, values, delta[:2]))


def talent_report(only_unknown=True):
    lines = []
    ids = sorted(talent_obs, key=lambda i: -talent_obs[i]["n"])
    for aid in ids:
        if only_unknown and aid in TALENT_NAMES:
            continue
        o = talent_obs[aid]
        cands = []
        for kw, c in o["kw"].items():
            recall = c / o["n"]
            prec = c / max(slot_kw_total.get(kw, 1), 1)
            cands.append((min(recall, prec), kw, c, recall, prec))
        cands.sort(reverse=True)
        line = f"ID {aid}: {o['n']}件（超本能 {o['super']}件 / 特性テキストが変化 {o['delta_n']}件）"
        lines.append(line)
        if cands and cands[0][0] >= 0.3:
            for sc, kw, c, rc, pr in cands[:2]:
                lines.append(f"    推定候補「{kw}」: 一致 {c}件（このID内 {rc:.0%} / そのキーワード全体のうち {pr:.0%}）")
        else:
            lines.append("    テキスト変化から推定できず → ステータス系の本能の可能性（効果値の例を参照）")
        for name, form, sup, mx, vals, delta in o["examples"]:
            lines.append(f"    例: {name[-24:]} 第{form}形態 {'超本能' if sup else '本能'} 最大Lv{mx} 効果値{vals} 増えた特性: {delta}")
    return "\n".join(lines)


def write_structure_debug(data, path="talent_debug.txt"):
    """本能が1件も取れなかったとき用: データ構造の要約を書き出す（原因調査用）。"""
    lines = []
    lines.append(f"JSON直下のキー: {list(data.keys())} / format={data.get('format')} / origin={data.get('origin')}")
    for k, v in (data.get("pools") or {}).items():
        head = v[0] if isinstance(v, list) and v else v
        lines.append(f"pools[{k}]: 型={type(v).__name__} 長さ={len(v) if hasattr(v, '__len__') else '-'} 先頭={json.dumps(head, ensure_ascii=False)[:300]}")
    lines.append("schema: " + json.dumps(data.get("schema"), ensure_ascii=False)[:2500])
    schema = data["schema"]
    idx = {n: i for i, n in enumerate(schema[0])}
    sidx = {n: i for i, n in enumerate(schema[1])}
    cidx = {n: i for i, n in enumerate(schema[2])} if len(schema) > 2 else {}
    shown = 0
    for r in data["rows"]:
        if r[0] in ("0013", "0009") and r[1] == 3 and shown < 2:
            lines.append(f"--- {r[0]} 第3形態 stats(生): " + json.dumps(r[idx["stats"]], ensure_ascii=False)[:3500])
            shown += 1
    from collections import Counter
    types = Counter()
    for r in data["rows"]:
        st = r[idx["stats"]]
        if isinstance(st, list) and len(st) > sidx.get("calculation", 0):
            calc = st[sidx["calculation"]]
            if isinstance(calc, list) and len(calc) > cidx.get("talents", 10**6):
                types[type(calc[cidx["talents"]]).__name__] += 1
            else:
                types["calc形式不明:" + type(calc).__name__] += 1
    lines.append(f"calculation.talents の型の集計: {dict(types)}")
    lines.append(f"解釈できなかったスロット例: {json.dumps(skipped_slots[:5], ensure_ascii=False)[:500]}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def parse_talents(stats, sidx, cidx, base_abilities, base_resist):
    """1形態分の本能・超本能情報を返す（本能が無ければ None）。
      slots           : 本能スロット一覧（能力ID・最大Lv・効果値・超本能かどうか）
      abilities_normal: 本能を解放した状態の特性テキスト（旧データ形式）
      abilities_full  : 超本能まで解放した状態の特性テキスト
      resist_*        : 同「耐性（〇〇）」
    """
    calc = stats[sidx["calculation"]]
    raw_slots = []
    if isinstance(calc, list) and len(calc) > cidx.get("talents", 10**6):
        raw_slots = calc[cidx["talents"]] or []
    if isinstance(raw_slots, int) and TALENT_POOL and 0 <= raw_slots < len(TALENT_POOL):
        raw_slots = TALENT_POOL[raw_slots]          # スロット一覧ごと辞書参照
    if not isinstance(raw_slots, list):
        raw_slots = []
    slots = []
    for sl in raw_slots:
        if isinstance(sl, int) and not isinstance(sl, bool) and TALENT_POOL and 0 <= sl < len(TALENT_POOL):
            sl = TALENT_POOL[sl]                    # スロット1件ごと辞書参照
        if isinstance(sl, list) and len(sl) >= 3:   # 配列形式 [slot, max, ability, min, values, requiredLevel]
            sl = dict(zip(SLOT_KEYS, sl))
        if not isinstance(sl, dict):
            skipped_slots.append(sl)
            continue
        aid = sl.get("ability")
        is_super = (sl.get("requiredLevel") or 0) > 0
        name = TALENT_NAMES.get(aid)
        if name is None:
            unknown_talent_ids.setdefault(aid, 0)
            unknown_talent_ids[aid] += 1
            name = f"本能ID{aid}"
        mode = classify_mode(aid, sl.get("values"), base_abilities)
        labels = PARAM_LABELS.get(aid)
        units = PARAM_UNITS.get(aid)
        if mode and aid in DURATION_IDS:
            labels, units = list(DURATION_LABELS[mode]), list(DURATION_UNITS[mode])
            if aid != 1 and mode == "new":      # 3番目（攻撃力の残存%）は攻撃力低下だけ
                labels, units = labels[:2], units[:2]
        elif mode == "chance_up" and labels:
            labels = ["発動確率の加算%"] + list(labels[1:])
        slots.append({
            "slot": sl.get("slot"), "id": aid, "name": name, "super": is_super,
            "max": sl.get("max"),                      # 最大Lv（従来キー。max_level と同じ）
            "max_level": sl.get("max"),
            "required_level": sl.get("requiredLevel") or 0,   # 解放に必要なキャラLv（超本能は60など）
            "min": sl.get("min"),                      # Lv1の効果値（4要素）
            "max_values": sl.get("values"),            # 最大Lvの効果値（4要素）
            "values": sl.get("values"),                # 従来キー（max_values と同じ）
            "mode": mode,                              # new / chance_up / duration_up / None(該当なし)
            "labels": labels,                          # 各要素の意味（不明なら None）
            "units": units,                            # 各要素の単位（不明なら None）
            "no_value": aid in NO_VALUE_IDS,           # True なら数値なし（min/max_values は無視）
        })
    if not slots:
        return None

    tm = stats[sidx["traitModes"]] if "traitModes" in sidx else None
    ab_n, rs_n = base_abilities, base_resist
    ab_f, rs_f = None, None
    if isinstance(tm, dict):
        if "normal" in tm:
            ab_n, rs_n = convert_traits(tm["normal"], enemy=False)
        if "full" in tm:
            ab_f, rs_f = convert_traits(tm["full"], enemy=False)
    if ab_f is None:
        ab_f, rs_f = ab_n, rs_n
    base_all = list(base_abilities) + list(base_resist)
    normal_all = list(ab_n) + list(rs_n)
    full_all = list(ab_f) + list(rs_f)
    def _pairs(lst):  # ['無効','（烈波）'] -> '無効（烈波）' にまとめる（診断用）
        out, i = [], 0
        while i < len(lst):
            if lst[i] == "無効" and i + 1 < len(lst) and lst[i + 1].startswith("（"):
                out.append("無効" + lst[i + 1]); i += 2
            else:
                out.append(lst[i]); i += 1
        return out
    base_all, normal_all, full_all = _pairs(base_all), _pairs(normal_all), _pairs(full_all)
    delta_n = [x for x in normal_all if x not in base_all]
    delta_s = [x for x in full_all if x not in normal_all]
    for sl in slots:
        _observe_slot(sl["id"], sl["super"], sl["values"], sl["max"], delta_s if sl["super"] else delta_n)
    return {
        "has_normal": any(not x["super"] for x in slots),
        "has_super": any(x["super"] for x in slots),
        "slots": slots,
        "abilities_normal": ab_n, "resist_normal": rs_n,
        "abilities_full": ab_f, "resist_full": rs_f,
    }


def build_form(stats, sidx, cidx):
    """JSONの1形態分(stats)を、旧データと同じ形式のdictにする。"""
    hp = stats[sidx["hp"]]
    atk = stats[sidx["attack"]]
    freq = stats[sidx["frequency"]]

    # 再生産F: 新JSONには「素の再生産値」(calculation.production)が入っている。
    # 旧サイトの表示値は max(2×素の値 + 10 − 264, 60)（研究・最大強化後のF）で一致を確認済み。
    calc = stats[sidx["calculation"]]
    prod = None
    if isinstance(calc, list) and len(calc) > cidx.get("production", 10**6):
        prod = calc[cidx["production"]]
    if isinstance(prod, (int, float)) and not isinstance(prod, bool):
        recharge = str(max(int(2 * prod + 10 - 264), 60))
    else:
        recharge = to_str_num(stats[sidx["production"]])

    abilities, resist = convert_traits(stats[sidx["traits"]], enemy=False)
    talents = parse_talents(stats, sidx, cidx, abilities, resist)

    # 攻撃タイミングの内訳（攻撃間隔短縮の本能の計算に必要）。
    #   攻撃頻度 = 攻撃発生(最後の攻撃) + max(後隙, 2×攻撃間隔 − 1)  ← 全形態で成立するか取得時に検証する
    def calc_get(key):
        if isinstance(calc, list) and key in cidx and len(calc) > cidx[key]:
            return calc[cidx[key]]
        return None
    form = {
        "hp": to_str_num(hp), "atk": to_str_num(atk),
        "dps": calc_dps(atk, freq, stats[sidx["dps"]]),
        "range": to_str_num(stats[sidx["range"]]),
        "speed": to_str_num(stats[sidx["speed"]]),
        "cost": to_str_num(stats[sidx["cost"]]),
        "recharge": recharge,
        "target": stats[sidx["area"]] if stats[sidx["area"]] in ("単体", "範囲") else "---",
        "atk_freq": to_str_num(freq),
        "atk_start": to_str_num(stats[sidx["start"]]),
        "kb": to_str_num(stats[sidx["kb"]]),
        "abilities": abilities,
        "resist": resist,
        "atk_interval": to_str_num(calc_get("attackInterval")),   # 攻撃間隔(tba)
        "backswing": to_str_num(calc_get("backswing")),           # 後隙
        "atk_start_last": to_str_num(calc_get("lastAttackStart")),  # 最後の攻撃の攻撃発生
    }
    if talents:
        form["talents"] = talents
    return form


def build_units(data):
    schema = data["schema"]
    idx = {n: i for i, n in enumerate(schema[0])}
    sidx = {n: i for i, n in enumerate(schema[1])}
    cidx = {n: i for i, n in enumerate(schema[2])}

    # 特性の参照辞書がJSON内にあれば使う（形式が変わっても落ちないようにするための保険）
    global TALENT_POOL
    talent_obs.clear()
    slot_kw_total.clear()
    slot_total[0] = 0
    unknown_talent_ids.clear()
    pools = data.get("pools") or {}
    candidates = list(pools.items()) + [(k, v) for k, v in data.items() if k not in ("rows", "pools", "schema")]

    def find_pool(pred, preferred):
        for k in preferred:
            v = pools.get(k) or data.get(k)
            if isinstance(v, list) and v:
                return v
        for _k, v in candidates:
            if isinstance(v, list) and v and pred(v[0]):
                return v
        return None

    scrape_common.TRAIT_POOL = find_pool(
        lambda x: (isinstance(x, (list, tuple)) and len(x) > 1 and isinstance(x[1], str))
        or (isinstance(x, dict) and "text" in x),
        ("traits", "trait", "traitPool"))
    TALENT_POOL = find_pool(lambda x: isinstance(x, dict) and "ability" in x,
                            ("talents", "talent", "talentPool", "pcoin", "slots"))
    scrape_common.UNRESOLVED.clear()
    skipped_slots.clear()

    need = ["hp", "attack", "frequency", "range", "speed", "cost", "production", "area", "start", "kb", "traits", "dps", "calculation"]  # traitModes は無くても動く
    missing = [k for k in need if k not in sidx]
    if missing:
        raise RuntimeError(f"JSONの列定義が想定と違います（見つからない列: {missing}）。schema={schema[1]}")

    units, skipped = {}, 0
    for row in data["rows"]:
        stats = row[idx["stats"]]
        if not isinstance(stats, list) or len(stats) <= max(sidx.values()):
            skipped += 1
            continue
        hp = stats[sidx["hp"]]
        if isinstance(hp, bool) or not isinstance(hp, (int, float)) or hp <= 0:
            skipped += 1  # 精霊など、ステータスを持たない行
            continue
        uid, form_no = row[idx["id"]], int(row[idx["form"]])
        u = units.setdefault(uid, {"names": {}, "forms": {}, "rarity": row[idx["rarity"]], "collab": False})
        u["names"][form_no] = row[idx["name"]]
        _ctx["name"], _ctx["form"] = f'{row[idx["id"]]} {row[idx["name"]]}', form_no
        u["forms"][form_no] = build_form(stats, sidx, cidx)
        u["collab"] = u["collab"] or bool(row[idx["collab"]])
    return units, skipped


def to_json_list(units):
    out = []
    for uid in sorted(units):
        u = units[uid]
        no = int(uid) + 1  # 新サイトの 0000 が 旧サイトの No.001
        names = [u["names"][k] for k in sorted(u["names"])]
        forms = {k: u["forms"].get(k) for k in (1, 2, 3, 4)}
        out.append({
            "name": f"にゃんこ大戦争DB  No.{no:03d} " + " ".join(names),
            "is_valid": True,
            "is_collabo": u["collab"],
            "rarity": u["rarity"],
            "form1": forms[1], "form2": forms[2], "form3": forms[3], "form4": forms[4],
            "url": f"{BASE}/unit/{uid}.html",
        })
    return out


# ---------------------------------------------------------------- 検証
def old_index():
    if not os.path.exists(JSON_FILE):
        return {}
    with open(JSON_FILE, "r", encoding="utf-8") as f:
        old = json.load(f)
    res = {}
    for u in old:
        m = re.search(r"No\.(\d+)", u.get("name", ""))
        if m:
            res[int(m.group(1))] = u
    return res


def compare_with_old(new_list, old):
    if not old:
        print("（旧JSONが無いため比較をスキップ）")
        return
    keys = ["hp", "atk", "dps", "range", "speed", "cost", "recharge", "target", "atk_freq", "atk_start"]
    bad = {k: 0 for k in keys}
    ab_diff = 0
    n_forms = n_units = 0
    samples = []
    for u in new_list:
        no = int(re.search(r"No\.(\d+)", u["name"]).group(1))
        o = old.get(no)
        if not o:
            continue
        n_units += 1
        for fk in ("form1", "form2", "form3", "form4"):
            a, b = u.get(fk), o.get(fk)
            if not a or not b:
                continue
            n_forms += 1
            for k in keys:
                va, vb = str(a.get(k)), str(b.get(k))
                if va != vb:
                    if k == "dps" and va.isdigit() and vb.isdigit() and abs(int(va) - int(vb)) <= 1:
                        continue  # 四捨五入の±1は許容
                    bad[k] += 1
                    if len(samples) < 12:
                        samples.append(f"No.{no:03d} {fk} {k}: 旧{vb} → 新{va}")
            if bool(a["abilities"]) != bool(b["abilities"]):
                ab_diff += 1
    print(f"旧データと比較: {n_units}キャラ / {n_forms}形態")
    print("項目ごとの不一致数:", {k: v for k, v in bad.items() if v} or "なし")
    print(f"特性の有無が異なる形態: {ab_diff}")
    for s in samples:
        print("  ", s)


def sanity(new_list):
    forms = [f for u in new_list for f in (u["form1"], u["form2"], u["form3"], u["form4"]) if f]
    miss = {k: sum(1 for f in forms if f[k] == "---") for k in ("hp", "atk", "dps", "range", "speed", "cost", "recharge", "target")}
    with_ab = sum(1 for f in forms if f["abilities"])
    rar = sum(1 for u in new_list if u["rarity"])
    collabo = sum(1 for u in new_list if u["is_collabo"])
    print(f"キャラ数 {len(new_list)} / 形態数 {len(forms)} / レアリティあり {rar} / コラボ {collabo} / 特性あり形態 {with_ab}")
    print("未取得(---)の件数:", {k: v for k, v in miss.items() if v} or "なし")
    ok_t = bad_t = 0
    bad_samples = []
    for u in new_list:
        for fk in ("form1", "form2", "form3", "form4"):
            f = u[fk]
            if not f:
                continue
            try:
                tba, back, fore, freq = (int(f["atk_interval"]), int(f["backswing"]),
                                         int(f["atk_start_last"]), int(f["atk_freq"]))
            except (TypeError, ValueError):
                continue
            if fore + max(back, 2 * tba - 1) == freq:
                ok_t += 1
            else:
                bad_t += 1
                if len(bad_samples) < 3:
                    bad_samples.append(f"{u['name'][-18:]} {fk}: 頻度{freq} ≠ 発生{fore}+max(後隙{back}, 2×間隔{tba}−1)")
    print(f"攻撃頻度の内訳チェック: 一致 {ok_t} / 不一致 {bad_t}")
    for b in bad_samples:
        print("   不一致例:", b)
    n_tal = sum(1 for f in forms if f.get("talents"))
    n_sup = sum(1 for f in forms if f.get("talents") and f["talents"]["has_super"])
    print(f"本能あり形態 {n_tal} / うち超本能あり {n_sup}")
    if unknown_talent_ids:
        print("⚠ 名前が未登録の本能ID（件数）:", dict(sorted(unknown_talent_ids.items(), key=lambda kv: -kv[1])))
        print("   → これらは「本能ID○」と表示されます。意味が分かれば TALENT_NAMES に追加してください。")
    return len(new_list), len(forms), miss


def json_has_talents(path):
    """既存JSONに本能データが1件でも入っているか。"""
    if not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        return False
    return any(u.get(k) and u[k].get("talents") for u in d for k in ("form1", "form2", "form3", "form4"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true", help="保存せず、既存JSONとの差分だけ確認")
    ap.add_argument("--dump", action="store_true", help="取得HTMLを debug_unit_list.html に保存")
    ap.add_argument("--force", action="store_true", help="本能が取れなくても既存の本能入りJSONを上書きする")
    ap.add_argument("--talent-report", action="store_true", help="本能IDの診断レポートを talent_report.txt に出力（全ID対象）")
    args = ap.parse_args()

    print("味方データ取得中（一覧ページ1枚・数MBあります）...")
    # サイト側のデータが毎回同じとは限らない（本能が入っていない版が返ることがある）ため、
    # 本能が1件も取れなかった場合は最大3回まで取り直す。
    MAX_TRIES = 3
    for attempt in range(1, MAX_TRIES + 1):
        html = fetch_html(LIST_URL, dump_path="debug_unit_list.html" if args.dump else None)
        data = extract_json_script(html, MARKER)
        if not data or "rows" not in data:
            with open("debug_unit_list.html", "w", encoding="utf-8") as f:
                f.write(html)
            print(f"❌ 埋め込みJSON（{MARKER}）が見つかりません。サイト構造が変わった可能性があります。")
            print("   debug_unit_list.html を保存しました。probe_site.py の結果と一緒に共有してください。")
            sys.exit(1)
        units, skipped = build_units(data)
        n_tal = sum(1 for u in units.values() for f in u["forms"].values() if f.get("talents"))
        print(f"[{attempt}回目] format={data.get('format')} origin={data.get('origin')} 行数={len(data['rows'])} "
              f"HTML={len(html):,}文字 本能あり形態={n_tal}")
        if n_tal > 0:
            break
        if attempt < MAX_TRIES:
            print("   本能が取れなかったため、少し待って取り直します...")
            import time
            time.sleep(5)
    print(f"ステータスなしでスキップした行: {skipped}")
    if scrape_common.UNRESOLVED:
        n_un = len(scrape_common.UNRESOLVED)
        print(f"⚠ 解釈できない特性データが {n_un} 件ありました（読み飛ばして続行します）")
        with open("trait_debug.txt", "w", encoding="utf-8") as f:
            f.write(f"pools のキー: {list((data.get('pools') or {}).keys())}\n")
            f.write(f"JSON直下のキー: {list(data.keys())}\n\n")
            for ex in scrape_common.UNRESOLVED[:15]:
                f.write("要素: " + json.dumps(ex["item"], ensure_ascii=False) + "\n")
                f.write("  同じリスト全体: " + json.dumps(ex["all"], ensure_ascii=False)[:600] + "\n")
        print("   詳細を trait_debug.txt に保存しました（内容を共有してもらえれば正しく解釈します）。")
    new_list = to_json_list(units)
    n, nforms, miss = sanity(new_list)
    n_tal_total = sum(1 for u in new_list for k in ("form1", "form2", "form3", "form4") if u[k] and u[k].get("talents"))
    if n_tal_total == 0:
        write_structure_debug(data)
        print("⚠ 本能が1件も取得できませんでした。データ構造の要約を talent_debug.txt に保存しました。")
        print("   この内容を共有してもらえれば、新しい形式に合わせて修正します。")
    rep = talent_report(only_unknown=not args.talent_report)
    if rep:
        with open("talent_report.txt", "w", encoding="utf-8") as f:
            f.write(rep)
        print("本能IDの診断レポートを talent_report.txt に出力しました（名前未登録のIDの意味を推定する材料です）。")
    compare_with_old(new_list, old_index())

    if n < 500 or miss["hp"] or miss["atk"]:
        print("❌ 取得結果が不自然なため保存しませんでした。上のレポートを共有してください。")
        sys.exit(1)
    if n_tal_total == 0 and not args.force and json_has_talents(JSON_FILE):
        print("❌ 今回のデータには本能が含まれていないため、本能入りの現在のJSONを守るために保存しませんでした。")
        print("   しばらくしてから再実行してください（どうしても上書きする場合は --force）。")
        if os.path.exists(JSON_FILE + ".bak"):
            print(f"   ※ {JSON_FILE}.bak にも本能が入っているか確認してください。")
        sys.exit(1)
    if args.verify:
        print("--verify のため保存しません。")
        return
    if os.path.exists(JSON_FILE):
        shutil.copy(JSON_FILE, JSON_FILE + ".bak")
    with open(JSON_FILE, "w", encoding="utf-8") as f:
        json.dump(new_list, f, ensure_ascii=False, indent=4)
    print(f"\n✅ 完了！ {n}キャラを {JSON_FILE} に保存しました（旧ファイルは {JSON_FILE}.bak）。")


if __name__ == "__main__":
    main()
