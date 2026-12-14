"""ingest_data.py / ingest_data_enemy.py 共通ヘルパー（新サイト構造対応）

にゃんこ大戦争DBの一覧ページ（/unit/list/all.html, /enemy/list/all.html）は、
全キャラのステータスを <script type="application/json"> として HTML に埋め込んでいます。
そのため個別ページを巡回せず、一覧ページを1回取得してJSONを読むだけで全データが揃います。

このモジュールは
  * 一覧ページの取得
  * 埋め込みJSONの取り出し
  * 新サイトの特性テキストを「旧データ形式」のテキストへ変換
を担当します。旧形式に寄せているのは、ally.py / enemy.py が特性テキストを
正規表現で解析しているため（無改造で動かすため）です。
"""
import json
import re
import time

import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en;q=0.8",
}


# ---------------------------------------------------------------- 取得
def fetch_html(url, retries=3, wait=3.0, dump_path=None):
    last = None
    for i in range(retries):
        try:
            res = requests.get(url, headers=HEADERS, timeout=60)
            res.raise_for_status()
            res.encoding = "utf-8"
            if dump_path:
                with open(dump_path, "w", encoding="utf-8") as f:
                    f.write(res.text)
            return res.text
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(wait * (i + 1))
    raise RuntimeError(f"取得失敗: {url} ({last})")


def extract_json_script(html, marker):
    """marker（例: 'data-list-status-data' や 'id="enemy-list-data"'）を含む
    <script> タグの中身をJSONとして読み込んで返す。見つからなければ None。"""
    pattern = r"<script[^>]*" + re.escape(marker) + r"[^>]*>(.*?)</script>"
    m = re.search(pattern, html, re.S)
    if not m:
        return None
    return json.loads(m.group(1).strip())


# ---------------------------------------------------------------- 数値ユーティリティ
def to_str_num(v):
    """数値を旧データと同じ「文字列の整数」にする。取れなければ '---'。"""
    if isinstance(v, bool) or v is None:
        return "---"
    if isinstance(v, (int, float)):
        return str(int(v)) if float(v).is_integer() else str(v)
    return "---"


def calc_dps(atk, freq, fallback=None):
    """旧サイトと同じ四捨五入のDPS（攻撃力 × 30 / 攻撃頻度F）。"""
    try:
        atk, freq = float(atk), float(freq)
        if freq > 0:
            return str(int(atk * 30 / freq + 0.5))
    except (TypeError, ValueError):
        pass
    return to_str_num(fallback)


# ---------------------------------------------------------------- 特性テキスト変換
# 新サイトの「複数属性（赤 黒）」の略称 -> 旧データの正式名
ABBR = {
    "赤": "赤い敵", "黒": "黒い敵", "白": "白い敵", "浮": "浮いてる敵",
    "メ": "メタルな敵", "メタル": "メタルな敵",
    "天": "天使", "エ": "エイリアン", "ゾ": "ゾンビ", "古": "古代種", "悪": "悪魔",
    "魔": "魔女", "使": "使徒",
}

ATK_UP_RE = re.compile(r"体力(\d+)％\s*[\d,]*\s*(以[下上])で攻撃力上昇（(\d+)％\s*[\d,]*\s*上昇）")


def _fmt(v):
    return str(int(v)) if float(v).is_integer() else ("%g" % v)


def _convert_line(line, enemy):
    line = line.strip()

    # 「全敵（… 除く）」 -> 旧形式「全ての敵（… 除く）」
    line = re.sub(r"全敵\s*（\s*([^）]*?)\s*）", r"全ての敵（\1）", line)

    # 新サイト「50％の確率でLv1デス烈波（…）」 -> 旧形式「倒されたら50％の確率でLv1烈波（…）」（敵の撃破時烈波）
    line = re.sub(r"^(\d+％の確率でLv\d+)デス烈波", r"倒されたら\1烈波", line)
    # 敵の「烈波カウンター」 -> 旧形式「烈波反射（…）」
    if enemy and line == "烈波カウンター":
        line = "烈波反射（被烈波で同Lv・射程の烈波を放つ）"

    # 「全ての敵（白 魔 使 除外）」「（メ 魔 使 除外）」 -> 旧形式「（白 魔 使 除く）」「（メタル 魔 使 除く）」
    def all_enemies(m):
        toks = [{"メ": "メタル"}.get(t, t) for t in m.group(1).split()]
        return "全ての敵（" + " ".join(toks) + " 除く）"
    line = re.sub(r"全ての敵（([^）]*?)\s*除外）", all_enemies, line)

    # 「対 複数属性（赤 黒）」 -> 「対 赤い敵 黒い敵」
    def multi(m):
        return "対 " + " ".join(ABBR.get(t, t) for t in m.group(1).split())
    line = re.sub(r"対\s*複数属性\s*（([^）]*)）", multi, line)

    # 体力が一定以下で攻撃力上昇
    #   新      : 体力33％ 3,646 以下で攻撃力上昇（50％ 850 上昇）
    #   旧(味方): 体力33％以下で攻撃力上昇（与ダメ x1.5）
    #   旧(敵)  : 残り体力33％以下で攻撃力50％上昇
    def atk_up(m):
        hp_pct, kind, up = int(m.group(1)), m.group(2), int(m.group(3))
        if enemy:
            return f"残り体力{hp_pct}％{kind}で攻撃力{up}％上昇"
        return f"体力{hp_pct}％{kind}で攻撃力上昇（与ダメ x{_fmt(1 + up / 100)}）"
    line = ATK_UP_RE.sub(atk_up, line)

    # 渾身の一撃（与ダメx3 12,345） -> （与ダメ x3）
    line = re.sub(r"渾身の一撃（与ダメ\s*[x×]?\s*([\d.]+)[^）]*）", r"渾身の一撃（与ダメ x\1）", line)
    # 新サイト表記: 渾身の一撃（追加ダメージx2 …） は「追加分の倍率」。旧表記の与ダメ(総倍率)は 1 + 追加 なので x3 に直す
    line = re.sub(r"渾身の一撃（追加ダメージ\s*[x×]?\s*([\d.]+)[^）]*）",
                  lambda m: "渾身の一撃（与ダメ x" + _fmt(1 + float(m.group(1))) + "）", line)

    # 30％の確率で攻撃力低下（攻撃力x0.5 144F（4.8秒）） -> 30％の確率で144F攻撃力50％に低下
    def atk_down(m):
        pct = int(round(float(m.group(2)) * 100))
        return f"{m.group(1)}％の確率で{m.group(3)}攻撃力{pct}％に低下"
    line = re.sub(r"(\d+)％の確率で攻撃力低下（攻撃力[x×]([\d.]+)\s*(\d+F)（[^）]*））", atk_down, line)

    # 味方の対お城: 対お城（与ダメx4 5,600） -> 対 敵城 与ダメ x4
    if not enemy:
        line = re.sub(r"対お城（与ダメ\s*[x×]?\s*([\d.]+)[^）]*）", r"対 敵城 与ダメ x\1", line)
    return re.sub(r"\s+", " ", line).strip()


# 特性辞書（呼び出し側がJSON内の辞書を見つけたら設定する）と、解釈できなかった要素の記録
TRAIT_POOL = None
UNRESOLVED = []


def convert_traits(traits, enemy=False):
    """新サイトの特性リスト [[id, text, params], ...]（または {'text':...} のリスト）を
    旧データ形式のテキストリストへ変換する。
    戻り値: (abilities, resist)
      abilities : 旧形式の特性テキスト（「無効」＋「（〇〇）」の2要素ペアを含む）
      resist    : 「耐性（〇〇）」。旧サイトには無かった情報なので別キーに退避
                  （特性欄に混ぜると「動きを遅くする」等を持つと誤判定されるため）
    """
    abilities, resist = [], []
    for t in traits or []:
        # 数値だけの要素は「特性辞書への参照」の可能性があるので、辞書があれば引く
        if isinstance(t, int) and not isinstance(t, bool) and TRAIT_POOL and 0 <= t < len(TRAIT_POOL):
            t = TRAIT_POOL[t]
        if isinstance(t, dict):
            text = t.get("text", "")
        elif isinstance(t, str):
            text = t
        elif isinstance(t, (list, tuple)) and len(t) > 1 and isinstance(t[1], str):
            text = t[1]
        else:
            UNRESOLVED.append({"item": t, "all": traits})  # 解釈できない要素は記録して読み飛ばす
            continue
        for raw in str(text).split("\n"):
            line = _convert_line(raw, enemy)
            if not line:
                continue
            if line.startswith("耐性（"):
                resist.append(line)
                continue
            m = re.match(r"^無効（([^）]*)）$", line)
            if m:
                abilities.extend(["無効", f"（{m.group(1)}）"])
                continue
            abilities.append(line)
    # 重複除去（順序維持。「無効」マーカーは複数あり得るので残す）
    seen, out = set(), []
    for a in abilities:
        if a == "無効" or a not in seen:
            seen.add(a)
            out.append(a)
    return out, resist
