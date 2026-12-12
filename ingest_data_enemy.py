"""敵データ収集（新サイト構造対応版）

データ元: https://battlecats-db.com/enemy/list/all.html
  敵データがJSONとして埋め込まれているため、1回取得するだけで全データが揃います。
出力  : nyanko_encyclopedia_enemy.json（従来と同じ形式。enemy.py は無改造で動きます）

使い方:
    python ingest_data_enemy.py            # 取得して保存（既存JSONは .bak に退避）
    python ingest_data_enemy.py --verify   # 保存せず、既存JSONとの差分だけ確認
    python ingest_data_enemy.py --dump     # 取得したHTMLを debug_enemy_list.html に保存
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
LIST_URL = BASE + "/enemy/list/all.html"
MARKER = 'id="enemy-list-data"'
JSON_FILE = "nyanko_encyclopedia_enemy.json"

# サイトの属性表記 -> enemy.py が使う属性id
ATTR_MAP = {
    "白い敵": "white", "赤い敵": "red", "黒い敵": "black", "浮いてる敵": "floating",
    "メタルな敵": "metal", "天使": "angel", "エイリアン": "alien", "ゾンビ": "zombie",
    "古代種": "ancient", "悪魔": "devil", "超生命体": "superorganism", "超獣": "superbeast",
    "超賢者": "sage", "怪人": "kaijin", "魔女": "witch", "使徒": "apostle",
    "無属性な敵": "none_attr", "無属性": "none_attr",
    "スターエイリアン": "star_alien", "エイリアン（スター）": "star_alien", "エイリアン(スター)": "star_alien",
}
unknown_attrs = set()


def convert_attributes(labels):
    ids = []
    for lab in labels or []:
        aid = ATTR_MAP.get(lab)
        if aid is None:
            unknown_attrs.add(lab)
            continue
        ids.append(aid)
        if aid == "star_alien" and "alien" not in ids:
            ids.append("alien")  # スターエイリアンは常にエイリアンでもある
    return ids


def build_enemies(data):
    pool = data.get("traitPool") or []
    out, bad = [], 0
    for row in data["rows"]:
        cfg = row.get("config") or {}
        hp = cfg.get("hp")
        attacks = cfg.get("attacks") or []
        if not isinstance(hp, (int, float)) or isinstance(hp, bool) or not attacks:
            bad += 1
            continue
        atk = sum(a for a in attacks if isinstance(a, (int, float)))
        freq = cfg.get("frequency")

        traits = []
        for ti in row.get("traits") or []:
            if isinstance(ti, int) and 0 <= ti < len(pool):
                traits.append(pool[ti])
        abilities, resist = convert_traits(traits, enemy=True)

        attrs = convert_attributes(row.get("attributes"))
        if not attrs:
            attrs = ["none_attr"]
        uid = str(row["id"])
        out.append({
            "name": f"にゃんこ大戦争DB  No.{int(uid):03d} {row['name']}",
            "is_valid": True,
            "is_collabo": bool(row.get("collab")),
            "attributes": attrs,
            "stats": {
                "hp": to_str_num(hp), "atk": to_str_num(atk),
                "dps": calc_dps(atk, freq),
                "range": to_str_num(cfg.get("range")),
                "speed": to_str_num(cfg.get("speed")),
                "target": "範囲" if cfg.get("area") else "単体",
                "atk_freq": to_str_num(freq),
                "atk_start": to_str_num(cfg.get("attackStart")),
                "kb": to_str_num(row.get("kb")),
                "money": to_str_num(cfg.get("money")),
                "abilities": abilities,
                "resist": resist,
            },
            "url": f"{BASE}/enemy/{uid}.html",
        })
    out.sort(key=lambda e: int(re.search(r"No\.(\d+)", e["name"]).group(1)))
    return out, bad


def old_index():
    if not os.path.exists(JSON_FILE):
        return {}
    with open(JSON_FILE, "r", encoding="utf-8") as f:
        old = json.load(f)
    res = {}
    for e in old:
        m = re.search(r"No\.(\d+)", e.get("name", ""))
        if m:
            res[int(m.group(1))] = e
    return res


def compare_with_old(new_list, old):
    if not old:
        print("（旧JSONが無いため比較をスキップ）")
        return
    keys = ["hp", "atk", "dps", "range", "speed", "target", "atk_freq", "atk_start"]
    bad = {k: 0 for k in keys}
    attr_diff = ab_diff = n = 0
    samples = []
    for e in new_list:
        no = int(re.search(r"No\.(\d+)", e["name"]).group(1))
        o = old.get(no)
        if not o:
            continue
        n += 1
        for k in keys:
            va, vb = str(e["stats"].get(k)), str(o["stats"].get(k))
            if va != vb:
                if k == "dps" and va.isdigit() and vb.isdigit() and abs(int(va) - int(vb)) <= 1:
                    continue
                bad[k] += 1
                if len(samples) < 12:
                    samples.append(f"No.{no:03d} {k}: 旧{vb} → 新{va}")
        if set(e["attributes"]) != set(o.get("attributes", [])):
            attr_diff += 1
            if len(samples) < 12:
                samples.append(f"No.{no:03d} 属性: 旧{sorted(o.get('attributes', []))} → 新{sorted(e['attributes'])}")
        if bool(e["stats"]["abilities"]) != bool(o["stats"].get("abilities")):
            ab_diff += 1
    print(f"旧データと比較: {n}体")
    print("項目ごとの不一致数:", {k: v for k, v in bad.items() if v} or "なし")
    print(f"属性が異なる敵: {attr_diff} / 特性の有無が異なる敵: {ab_diff}")
    for s in samples:
        print("  ", s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--dump", action="store_true")
    args = ap.parse_args()

    print("敵データ取得中（一覧ページ1枚）...")
    html = fetch_html(LIST_URL, dump_path="debug_enemy_list.html" if args.dump else None)
    data = extract_json_script(html, MARKER)
    if not data or "rows" not in data:
        with open("debug_enemy_list.html", "w", encoding="utf-8") as f:
            f.write(html)
        print(f"❌ 埋め込みJSON（{MARKER}）が見つかりません。debug_enemy_list.html を保存しました。")
        sys.exit(1)
    print(f"JSON読み込みOK: 行数={len(data['rows'])} / 特性辞書={len(data.get('traitPool') or [])}件")

    enemies, bad = build_enemies(data)
    with_ab = sum(1 for e in enemies if e["stats"]["abilities"])
    collabo = sum(1 for e in enemies if e["is_collabo"])
    print(f"敵数 {len(enemies)} / 解析できなかった行 {bad} / コラボ {collabo} / 特性あり {with_ab}")
    if unknown_attrs:
        print("⚠ 未対応の属性表記（enemy.py側に無いため無視しました）:", sorted(unknown_attrs))
    compare_with_old(enemies, old_index())

    if len(enemies) < 200:
        print("❌ 取得結果が不自然なため保存しませんでした。")
        sys.exit(1)
    if args.verify:
        print("--verify のため保存しません。")
        return
    if os.path.exists(JSON_FILE):
        shutil.copy(JSON_FILE, JSON_FILE + ".bak")
    with open(JSON_FILE, "w", encoding="utf-8") as f:
        json.dump(enemies, f, ensure_ascii=False, indent=4)
    print(f"\n✅ 完了！ {len(enemies)}体のデータを {JSON_FILE} に保存しました（旧ファイルは {JSON_FILE}.bak）。")


if __name__ == "__main__":
    main()
