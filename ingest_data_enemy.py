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
    "メタル": "metal",   # サイトの表記は「メタル」（「メタルな敵」ではない）
    "無属性な敵": "none_attr", "無属性": "none_attr",
    "スターエイリアン": "star_alien", "エイリアン（スター）": "star_alien", "エイリアン(スター)": "star_alien",
}
# 敵の「お城」は属性ではなく敵城タイプの表記。図鑑の属性絞り込みには無いので、警告を出さず無視する
IGNORED_ATTRS = {"お城"}
unknown_attrs = set()


def convert_attributes(labels):
    ids = []
    for lab in labels or []:
        if lab in IGNORED_ATTRS:
            continue
        aid = ATTR_MAP.get(lab)
        if aid is None and lab.startswith("メタル"):
            aid = "metal"                              # 「メタル〇〇」系の表記ゆれ
        if aid is None:
            unknown_attrs.add(lab)
            continue
        ids.append(aid)
        if aid == "star_alien" and "alien" not in ids:
            ids.append("alien")  # スターエイリアンは常にエイリアンでもある
    return ids


def normalize_rows(data):
    """各行が配列（項目名なし）になっている新形式を、従来の辞書形式（項目名つき）に直す。
    列名は data["schema"] から取る。schema は
      [行の列名リスト, config の列名リスト]  /  行の列名リストだけ  /  {"rows": [...], "config": [...]}
    のいずれにも対応する。辞書形式ならそのまま返す。対応できなければ None。"""
    rows = data.get("rows") or []
    if not rows or isinstance(rows[0], dict):
        return rows
    schema = data.get("rowSchema") or data.get("schema")      # 現行は rowSchema（{"row": [...], "config": [...]}）
    names = sub = None
    if isinstance(schema, dict):
        names = schema.get("rows") or schema.get("row")
        sub = schema.get("config") or schema.get("stats")
    elif isinstance(schema, list) and schema:
        if isinstance(schema[0], list):
            names = schema[0]
            sub = schema[1] if len(schema) > 1 and isinstance(schema[1], list) else None
        elif all(isinstance(x, str) for x in schema):
            names = schema
    if not names:
        return None
    out = []
    for r in rows:
        if not isinstance(r, list):
            return None
        d = dict(zip(names, r))
        cfg = d.get("config")
        if isinstance(cfg, list) and sub:
            d["config"] = dict(zip(sub, cfg))
        out.append(d)
    return out


def write_structure_debug(data, path="enemy_debug.txt"):
    """読み取れなかったときの原因調査用に、データ構造の要約を書き出す。"""
    lines = [f"JSON直下のキー: {list(data.keys())}"]
    for k, v in data.items():
        if k == "rows":
            lines.append(f"rows: {len(v)}行 / 1行目の型={type(v[0]).__name__ if v else '-'}")
            continue
        head = v[0] if isinstance(v, list) and v else v
        lines.append(f"[{k}] 型={type(v).__name__} 長さ={len(v) if hasattr(v, '__len__') else '-'} 先頭={json.dumps(head, ensure_ascii=False)[:500]}")
    lines.append("schema: " + json.dumps(data.get("schema") or data.get("rowSchema"), ensure_ascii=False)[:3000])
    for i, r in enumerate((data.get("rows") or [])[:3]):
        lines.append(f"--- 行{i}(生): " + json.dumps(r, ensure_ascii=False)[:2500])
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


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

    rows = normalize_rows(data)
    ok_rows = bool(rows) and isinstance(rows[0], dict) and isinstance((rows[0].get("config") or {}), dict) \
        and "hp" in (rows[0].get("config") or {})
    if not ok_rows:
        write_structure_debug(data)
        print("❌ 敵データの形式が想定と違うため読み取れませんでした（行の列名やconfigの形式が不明）。")
        print("   データ構造の要約を enemy_debug.txt に保存しました。その内容を共有してもらえれば、新しい形式に合わせます。")
        sys.exit(1)
    data["rows"] = rows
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
