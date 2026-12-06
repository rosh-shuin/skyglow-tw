"""CODiS: the filters its station table sends to api/station, the station list attributes of the cloud-sea pair
stations, and one station-day request. Read-only, paced. Writes results/probe_codis/report2.md."""
import argparse, json, re, time
from pathlib import Path
import requests
S = requests.Session(); S.headers["User-Agent"] = "skyglow-tw research (github.com/rosh-shuin/skyglow-tw)"
B = "https://codis.cwa.gov.tw"
WANT = ["C2H950", "82H320", "K2E710", "C2E990", "C0UA30", "C0UB90", "C0I380", "467530", "C0H9A0", "466910", "466930"]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="results"); a = ap.parse_args()
    out = Path(a.out) / "probe_codis"; out.mkdir(parents=True, exist_ok=True)
    L = []
    js = S.get(f"{B}/Pages/StationData/stn-tool/stn-config.js", timeout=60).text
    for kw in ("date_key_map", "filters: function", "get_range", "stn_type", "report_month", "table_date", "menu_type ="):
        for m in list(re.finditer(re.escape(kw), js))[:3]:
            L.append(f"--- {kw} @ {m.start()}\n{js[max(0, m.start()-400):m.end()+1200]}")
    time.sleep(1)
    r = S.post(f"{B}/api/station_list", timeout=90)
    data = r.json().get("data", [])
    L.append("attributes: " + json.dumps([(g.get("stationAttribute"), len(g.get("item", []))) for g in data], ensure_ascii=False))
    for g in data:
        for it in g.get("item", []):
            if it.get("stationID") in WANT:
                L.append(f"{g.get('stationAttribute')}: " + json.dumps({k: it.get(k) for k in ("stationID", "stationName", "altitude", "stationAttribute", "obsFrequency", "dataStartDate", "dataEndDate", "flag", "obs_station_flag", "chargeIns")}, ensure_ascii=False))
    (out / "report2.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L)[:30000])

if __name__ == "__main__":
    main()
