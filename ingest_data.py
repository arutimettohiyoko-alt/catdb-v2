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
    1: "攻撃力低下", 2: "動きを止める", 3: "動きを遅くする",
    10: "体力低下時の攻撃力上昇", 11: "1度だけ生き残る", 17: "波動",
    20: "動きを遅くする耐性", 22: "波動耐性", 44: "攻撃力低下無効",
    25: "生産コスト割引", 31: "基本攻撃力アップ", 32: "基本体力アップ",
    46: "動きを遅くする無効", 55: "烈波無効", 67: "爆波",
    27: "移動速度アップ(推定)",
}
unknown_talent_ids = {}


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
    slots = []
    for sl in raw_slots:
        if not isinstance(sl, dict):
            continue
        aid = sl.get("ability")
        is_super = (sl.get("requiredLevel") or 0) > 0
        name = TALENT_NAMES.get(aid)
        if name is None:
            unknown_talent_ids.setdefault(aid, 0)
            unknown_talent_ids[aid] += 1
            name = f"本能ID{aid}"
        slots.append({
            "slot": sl.get("slot"), "id": aid, "name": name, "super": is_super,
            "max": sl.get("max"), "values": sl.get("values"),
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
    }
    if talents:
        form["talents"] = talents
    return form


def build_units(data):
    schema = data["schema"]
    idx = {n: i for i, n in enumerate(schema[0])}
    sidx = {n: i for i, n in enumerate(schema[1])}
    cidx = {n: i for i, n in enumerate(schema[2])}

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
    n_tal = sum(1 for f in forms if f.get("talents"))
    n_sup = sum(1 for f in forms if f.get("talents") and f["talents"]["has_super"])
    print(f"本能あり形態 {n_tal} / うち超本能あり {n_sup}")
    if unknown_talent_ids:
        print("⚠ 名前が未登録の本能ID（件数）:", dict(sorted(unknown_talent_ids.items(), key=lambda kv: -kv[1])))
        print("   → これらは「本能ID○」と表示されます。意味が分かれば TALENT_NAMES に追加してください。")
    return len(new_list), len(forms), miss


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true", help="保存せず、既存JSONとの差分だけ確認")
    ap.add_argument("--dump", action="store_true", help="取得HTMLを debug_unit_list.html に保存")
    args = ap.parse_args()

    print("味方データ取得中（一覧ページ1枚・数MBあります）...")
    html = fetch_html(LIST_URL, dump_path="debug_unit_list.html" if args.dump else None)
    data = extract_json_script(html, MARKER)
    if not data or "rows" not in data:
        with open("debug_unit_list.html", "w", encoding="utf-8") as f:
            f.write(html)
        print(f"❌ 埋め込みJSON（{MARKER}）が見つかりません。サイト構造が変わった可能性があります。")
        print("   debug_unit_list.html を保存しました。probe_site.py の結果と一緒に共有してください。")
        sys.exit(1)
    print(f"JSON読み込みOK: format={data.get('format')} / 行数={len(data['rows'])}")

    units, skipped = build_units(data)
    print(f"ステータスなしでスキップした行: {skipped}")
    new_list = to_json_list(units)
    n, nforms, miss = sanity(new_list)
    compare_with_old(new_list, old_index())

    if n < 500 or miss["hp"] or miss["atk"]:
        print("❌ 取得結果が不自然なため保存しませんでした。上のレポートを共有してください。")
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
