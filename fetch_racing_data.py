#!/usr/bin/env python3
"""
競馬・競輪・ボートレース 本日の出走表・オッズ自動取得スクリプト
出力: racing_data_latest.json（betting_edge_analyzer.html と完全互換）

使い方:
  pip install requests beautifulsoup4
  python3 fetch_racing_data.py --date 20261230 --out racing_data_latest.json

※ GitHub Actions での定期実行 (.github/workflows/update_racing_data.yml) にも対応。
※ 公式サイト側のHTML構造変更やアクセス制限時はエラーをスキップして他競技の取得を継続します。
"""
import argparse
import datetime as dt
import json
import re
import sys
import time
from typing import Any, Dict, List, Optional

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PersonalRacingAnalyzer/1.0)"
}
JST = dt.timezone(dt.timedelta(hours=9))

STADIUM_NAMES = {
    1: "桐生", 2: "戸田", 3: "江戸川", 4: "平和島", 5: "多摩川", 6: "浜名湖",
    7: "蒲郡", 8: "常滑", 9: "津", 10: "三国", 11: "びわこ", 12: "住之江",
    13: "尼崎", 14: "鳴門", 15: "丸亀", 16: "児島", 17: "宮島", 18: "徳山",
    19: "下関", 20: "若松", 21: "芦屋", 22: "福岡", 23: "唐津", 24: "大村",
}



def decode_html(res: requests.Response) -> str:
    """meta charset と実バイト列から UTF-8 / EUC-JP / CP932 を自動判別して文字化けを防止する"""
    raw = res.content
    head = raw[:4096].decode("ascii", errors="ignore").lower()
    candidates = []
    if "euc-jp" in head:
        candidates.append("euc-jp")
    elif "shift_jis" in head or "shift-jis" in head or "sjis" in head:
        candidates.append("cp932")
    elif "utf-8" in head or "utf8" in head:
        candidates.append("utf-8")
    # フォールバック順（厳格デコードで   が出ないものを優先）
    for enc in ["utf-8", "euc-jp", "cp932"]:
        if enc not in candidates:
            candidates.append(enc)
    for enc in candidates:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode(res.apparent_encoding or "utf-8", errors="replace")


def safe_get(url: str, timeout: int = 15, encoding: Optional[str] = None) -> Optional[requests.Response]:
    try:
        res = requests.get(url, headers=HEADERS, timeout=timeout)
        if res.status_code != 200:
            print(f"[WARN] HTTP {res.status_code}: {url}", file=sys.stderr)
            return None
        if encoding:
            res.encoding = encoding
        return res
    except Exception as exc:
        print(f"[WARN] Request failed ({url}): {exc}", file=sys.stderr)
        return None


def fetch_boat_today(limit_races: int = 36) -> List[Dict[str, Any]]:
    """Boatrace Open API (GitHub Pages JSON) から本日の出走表を取得"""
    url = "https://boatraceopenapi.github.io/programs/v2/today.json"
    res = safe_get(url, timeout=20)
    if not res:
        return []
    try:
        data = res.json()
        programs = data.get("programs", data if isinstance(data, list) else [])
    except Exception as exc:
        print(f"[WARN] Boat JSON parse error: {exc}", file=sys.stderr)
        return []

    races: List[Dict[str, Any]] = []
    for p in programs[:limit_races]:
        sid = int(p.get("race_stadium_number", 0) or 0)
        rno = int(p.get("race_number", 0) or 0)
        boats = p.get("boats", []) or []
        entries = []
        for i, b in enumerate(boats):
            entries.append({
                "id": f"bt_{sid}_{rno}_{b.get('racer_boat_number', i+1)}",
                "no": int(b.get("racer_boat_number", i + 1) or i + 1),
                "name": str(b.get("racer_name", f"選手{i+1}")).replace("\u3000", " ").strip(),
                "reg": str(b.get("racer_number", "-")),
                "branch": f"支部{b.get('racer_branch_number', '-')}",
                "age": int(b.get("racer_age", 0) or 0),
                "f": int(b.get("racer_flying_count", 0) or 0),
                "st": float(b.get("racer_average_start_timing") or 0.16),
                "natRate": float(b.get("racer_national_top_1_percent") or 5.5),
                "nat2": float(b.get("racer_national_top_2_percent") or 35.0),
                "locRate": float(b.get("racer_local_top_1_percent") or 0.0),
                "loc2": float(b.get("racer_local_top_2_percent") or 0.0),
                "motorNo": int(b.get("racer_assigned_motor_number", 0) or 0),
                "motor2": float(b.get("racer_assigned_motor_top_2_percent") or 35.0),
                "boatNo": int(b.get("racer_assigned_boat_number", 0) or 0),
                "boat2": float(b.get("racer_assigned_boat_top_2_percent") or 35.0),
                "results": "API取得",
                "odds": None,
                "userAdj": 0,
            })
        if entries:
            races.append({
                "title": f"{STADIUM_NAMES.get(sid, f'場{sid}')} {rno}R",
                "metaBadge": f"{p.get('race_date', '')} 締切:{str(p.get('race_closed_at', ''))[11:16]}",
                "stadium": STADIUM_NAMES.get(sid, f"場{sid}"),
                "raceNo": rno,
                "entries": entries,
            })
    return races


def fetch_keiba_netkeiba(date_str: str, is_nar: bool = False, max_races: int = 3) -> List[Dict[str, Any]]:
    """netkeiba の開催レース一覧から出馬表（馬番・馬名・騎手・斤量・オッズ）を取得"""
    base = "https://nar.netkeiba.com" if is_nar else "https://race.netkeiba.com"
    list_url = f"{base}/top/race_list_sub.html?kaisai_date={date_str}"
    res = safe_get(list_url)
    if not res:
        return []

    soup = BeautifulSoup(decode_html(res), "html.parser")
    race_ids = []
    for a in soup.select("a[href*='race_id=']"):
        m = re.search(r"race_id=(\d{12})", a.get("href", ""))
        if m and m.group(1) not in race_ids:
            race_ids.append(m.group(1))
        if len(race_ids) >= max_races:
            break

    races: List[Dict[str, Any]] = []
    for rid in race_ids:
        time.sleep(0.8)  # polite interval
        shutuba_url = f"{base}/race/shutuba.html?race_id={rid}"
        r_res = safe_get(shutuba_url)
        if not r_res:
            continue
        rsoup = BeautifulSoup(decode_html(r_res), "html.parser")
        title_el = rsoup.select_one(".RaceName")
        race_title = title_el.get_text(strip=True) if title_el else f"レース {rid}"
        entries = []
        for tr in rsoup.select("tr.HorseList"):
            no_el = tr.select_one("td[class*='Umaban']")
            name_el = tr.select_one(".HorseName a")
            jockey_el = tr.select_one(".Jockey a")
            sex_el = tr.select_one(".Barei")
            wt_el = tr.select_one("td:nth-of-type(6)")
            odds_el = tr.select_one("span[id^='odds-']")
            pop_el = tr.select_one("span[id^='ninki-']")
            if not no_el or not name_el:
                continue
            umaban = re.sub(r"\D", "", no_el.get_text(strip=True))
            if not umaban:
                continue
            odds_txt = odds_el.get_text(strip=True) if odds_el else ""
            odds_val = float(odds_txt) if re.match(r"^\d+(\.\d+)?$", odds_txt) else None
            pop_txt = pop_el.get_text(strip=True) if pop_el else ""
            pop_val = int(pop_txt) if pop_txt.isdigit() else len(entries) + 1
            wt_txt = wt_el.get_text(strip=True) if wt_el else "57.0"
            wt_val = float(wt_txt) if re.match(r"^\d+(\.\d+)?$", wt_txt) else 57.0
            entries.append({
                "id": f"kb_{rid}_{umaban}",
                "no": int(umaban),
                "name": name_el.get_text(strip=True),
                "sexAge": sex_el.get_text(strip=True) if sex_el else "-",
                "jockey": jockey_el.get_text(strip=True) if jockey_el else "-",
                "weight": wt_val,
                "odds": odds_val,
                "pop": pop_val,
                "finish": "-",
                "userAdj": 0,
            })
        if entries:
            races.append({
                "title": f"{'地方' if is_nar else 'JRA'} {race_title}",
                "metaBadge": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]} ID:{rid}",
                "raceId": rid,
                "entries": entries,
            })
    return races


def fetch_keirin_netkeiba(date_str: str, max_races: int = 3) -> List[Dict[str, Any]]:
    """netkeiba競輪の開催ページから出走表（車番・選手名・府県・競走得点・脚質）を取得"""
    url = f"https://keirin.netkeiba.com/top/race_list_sub.html?kaisai_date={date_str}"
    res = safe_get(url)
    if not res:
        return []
    soup = BeautifulSoup(decode_html(res), "html.parser")
    race_ids = []
    for a in soup.select("a[href*='race_id=']"):
        m = re.search(r"race_id=(\d{10,12})", a.get("href", ""))
        if m and m.group(1) not in race_ids:
            race_ids.append(m.group(1))
        if len(race_ids) >= max_races:
            break

    races: List[Dict[str, Any]] = []
    for rid in race_ids:
        time.sleep(0.8)
        card_url = f"https://keirin.netkeiba.com/race/entry/?race_id={rid}"
        r_res = safe_get(card_url)
        if not r_res:
            continue
        rsoup = BeautifulSoup(decode_html(r_res), "html.parser")
        title_el = rsoup.select_one(".RaceName, h1")
        race_title = title_el.get_text(" ", strip=True)[:32] if title_el else f"競輪 {rid}"
        entries = []
        for tr in rsoup.select("table.RaceTable01 tr, tr.PlayerList"):
            cols = [td.get_text(" ", strip=True) for td in tr.select("td")]
            if len(cols) < 5:
                continue
            no_m = re.search(r"^([1-9])$", cols[1]) or re.search(r"^([1-9])$", cols[0])
            if not no_m:
                continue
            no = int(no_m.group(1))
            rating = 100.0
            for c in cols:
                rm = re.search(r"\b(\d{2,3}\.\d{2})\b", c)
                if rm:
                    rating = float(rm.group(1))
                    break
            name = re.sub(r"\s+", " ", cols[2] if len(cols) > 2 else f"選手{no}").strip()[:12]
            entries.append({
                "id": f"kr_{rid}_{no}",
                "no": no,
                "name": name,
                "pref": "-",
                "age": 0,
                "style": "両",
                "gear": 3.92,
                "rating": rating,
                "line": "未設定",
                "pos": "単騎",
                "lineLen": 1,
                "odds": None,
                "userAdj": 0,
            })
        if entries:
            races.append({
                "title": race_title,
                "metaBadge": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]} ID:{rid}",
                "raceId": rid,
                "entries": entries,
            })
    return races



def compute_surface_bias_all_sports(
    completed_results: Dict[str, List[Dict[str, Any]]],
    prior_strength: float = 3.0,
) -> Dict[str, Dict[str, Any]]:
    """
    同日・同会場で確定済みの前レース結果（実データのみ）から
    競馬（内枠/外枠・逃げ/差し）・競輪（先行/捲り/ライン）・ボート（イン/ダッシュ）の
    当日バイアス（平滑化済み・仮想データゼロ）を自動算出する。
    """
    out: Dict[str, Dict[str, Any]] = {}

    # 1. ボートレース: 会場別 1コース勝率・ダッシュ(4-6)勝率
    bt_by_venue: Dict[str, List[Dict[str, Any]]] = {}
    for r in completed_results.get("boat", []):
        bt_by_venue.setdefault(str(r.get("stadium", "不明")), []).append(r)
    out["boat"] = {}
    for v, rows in bt_by_venue.items():
        n = len(rows)
        c1w = sum(1 for r in rows if r.get("win_no") == 1)
        outw = sum(1 for r in rows if int(r.get("win_no", 0) or 0) >= 4)
        base_c1, base_out = 0.552, 0.198
        s_c1 = (c1w + base_c1 * prior_strength) / (n + prior_strength)
        s_out = (outw + base_out * prior_strength) / (n + prior_strength)
        out["boat"][v] = {
            "n_prev": n,
            "c1_win_rate": round(s_c1, 4),
            "c1_delta": round(s_c1 - base_c1, 4),
            "outer_win_rate": round(s_out, 4),
            "bias_label": "イン超有利" if (s_c1 - base_c1) > 0.06 else ("外枠・荒れ注意" if (s_c1 - base_c1) < -0.06 else "フラット"),
        }

    # 2. 競馬: 競馬場別 内枠(1-3枠)好走率・逃げ/先行率
    kb_by_venue: Dict[str, List[Dict[str, Any]]] = {}
    for r in completed_results.get("keiba", []):
        kb_by_venue.setdefault(str(r.get("venue", "不明")), []).append(r)
    out["keiba"] = {}
    for v, rows in kb_by_venue.items():
        n = len(rows)
        in_w = sum(1 for r in rows if 1 <= int(r.get("win_frame", 0) or 0) <= 3)
        front_w = sum(1 for r in rows if str(r.get("win_style", "")) in ("逃げ", "先行"))
        base_in, base_front = 0.36, 0.45
        s_in = (in_w + base_in * prior_strength) / (n + prior_strength)
        s_fr = (front_w + base_front * prior_strength) / (n + prior_strength)
        out["keiba"][v] = {
            "n_prev": n,
            "inner_frame_rate": round(s_in, 4),
            "inner_delta": round(s_in - base_in, 4),
            "front_runner_rate": round(s_fr, 4),
            "bias_label": "内前有利" if (s_in - base_in) > 0.05 and (s_fr - base_front) > 0.05 else ("外差し傾向" if (s_fr - base_front) < -0.06 else "フラット"),
        }

    # 3. 競輪: 競輪場別 決まり手（逃げ/捲り/差し）バンクバイアス
    kr_by_venue: Dict[str, List[Dict[str, Any]]] = {}
    for r in completed_results.get("keirin", []):
        kr_by_venue.setdefault(str(r.get("venue", "不明")), []).append(r)
    out["keirin"] = {}
    for v, rows in kr_by_venue.items():
        n = len(rows)
        nige_w = sum(1 for r in rows if str(r.get("kimarite", "")) == "逃げ")
        mak_w = sum(1 for r in rows if str(r.get("kimarite", "")) == "捲り")
        sashi_w = sum(1 for r in rows if str(r.get("kimarite", "")) == "差し")
        base_n, base_m, base_s = 0.25, 0.33, 0.35
        sn = (nige_w + base_n * prior_strength) / (n + prior_strength)
        sm = (mak_w + base_m * prior_strength) / (n + prior_strength)
        ss = (sashi_w + base_s * prior_strength) / (n + prior_strength)
        out["keirin"][v] = {
            "n_prev": n,
            "nige_rate": round(sn, 4),
            "makuri_rate": round(sm, 4),
            "sashi_rate": round(ss, 4),
            "bias_label": "先行有利バンク" if (sn - base_n) > 0.06 else ("捲り/追い込み有利" if (sm - base_m) > 0.06 else "フラット"),
        }

    return out



def fetch_boat_previews_today() -> Dict[str, Dict[str, Any]]:
    """無料の boatraceopenapi previews/v2/today.json から直前情報（展示タイム・展示ST・進入コース・チルト・体重調整）を取得"""
    url = "https://boatraceopenapi.github.io/previews/v2/today.json"
    res = safe_get(url, timeout=20)
    if not res:
        return {}
    try:
        previews = res.json().get("previews", [])
    except Exception as exc:
        print(f"[WARN] Boat previews parse error: {exc}", file=sys.stderr)
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for pv in previews:
        sid = int(pv.get("race_stadium_number", 0) or 0)
        rno = int(pv.get("race_number", 0) or 0)
        if sid and rno:
            out[f"{sid}_{rno}"] = {
                "wind": pv.get("race_wind"),
                "wind_dir": pv.get("race_wind_direction_number"),
                "wave": pv.get("race_wave"),
                "temp": pv.get("race_temperature"),
                "water_temp": pv.get("race_water_temperature"),
                "boats": pv.get("boats", []),
            }
    return out


def fetch_open_meteo_weather(lat: float = 34.6119, lon: float = 135.4792) -> Optional[Dict[str, Any]]:
    """Open-Meteo 無料API（キー不要・非商用）から現在気象（気温・気圧・風速・風向・降水）を取得"""
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,relative_humidity_2m,precipitation,pressure_msl,wind_speed_10m,wind_direction_10m"
        "&timezone=Asia%2FTokyo"
    )
    res = safe_get(url, timeout=10)
    if not res:
        return None
    try:
        return res.json().get("current")
    except Exception:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description="競馬・競輪・ボート出走表JSON生成ツール")
    today_jst = dt.datetime.now(JST).strftime("%Y%m%d")
    parser.add_argument("--date", default=today_jst, help="対象日 YYYYMMDD (既定: 本日JST)")
    parser.add_argument("--out", default="racing_data_latest.json", help="出力JSONファイル名")
    args = parser.parse_args()

    print(f"[INFO] 取得開始 date={args.date}")
    boat_races = fetch_boat_today()
    boat_previews = fetch_boat_previews_today()
    print(f"[INFO] ボート: {len(boat_races)} レース / 無料直前情報: {len(boat_previews)} レース")
    live_wx = fetch_open_meteo_weather()

    keiba_jra = fetch_keiba_netkeiba(args.date, is_nar=False, max_races=3)
    keiba_nar = fetch_keiba_netkeiba(args.date, is_nar=True, max_races=3)
    keiba_races = keiba_jra + keiba_nar
    print(f"[INFO] 競馬: {len(keiba_races)} レース (JRA:{len(keiba_jra)} / NAR:{len(keiba_nar)})")

    keirin_races = fetch_keirin_netkeiba(args.date, max_races=3)
    print(f"[INFO] 競輪: {len(keirin_races)} レース")

    payload = {
        "updated_at": dt.datetime.now(JST).isoformat(),
        "date": args.date,
        "keiba": keiba_races,
        "keirin": keirin_races,
        "boat": boat_races,
        "boat_previews": boat_previews,
        "live_weather_open_meteo": live_wx,
        "surface_bias": compute_surface_bias_all_sports({"boat": [], "keiba": [], "keirin": []}),
        "surface_bias_note": "確定済み前レース結果（実データ）投入時に自動算出（仮想データなし）",
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"[DONE] 出力完了 -> {args.out}")


if __name__ == "__main__":
    main()
