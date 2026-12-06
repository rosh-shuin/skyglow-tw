"""Find how CODiS's own page asks for station data (its script), then try one station-day. Read-only, a handful of
requests, paced. Writes results/probe_codis/report.md."""
import argparse, json, re, time
from pathlib import Path
import requests
S = requests.Session(); S.headers["User-Agent"] = "skyglow-tw research (github.com/rosh-shuin/skyglow-tw)"
B = "https://codis.cwa.gov.tw"

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="results"); a = ap.parse_args()
    out = Path(a.out) / "probe_codis"; out.mkdir(parents=True, exist_ok=True)
    L = []
    html = S.get(f"{B}/StationData", timeout=60).text
    srcs = re.findall(r'<script[^>]+src="([^"]+)"', html)
    L.append(f"scripts: {srcs}")
    for src in srcs:
        if src.startswith("http") and "codis" not in src: continue
        url = src if src.startswith("http") else B + ("" if src.startswith("/") else "/") + src
        try:
            js = S.get(url, timeout=60).text
        except Exception as e:
            L.append(f"{url}: {e!r}"); continue
        hits = sorted(set(re.findall(r"""['"`](/?api/[A-Za-z0-9_/\-]+)['"`]""", js)))
        L.append(f"{url} ({len(js)} chars) api paths: {hits}")
        for h in hits[:12]:
            for m in re.finditer(re.escape(h), js):
                L.append(f"  ...{js[max(0, m.start()-300):m.end()+500]!r}")
                break
        time.sleep(1)
    # station list
    for path in ("/api/station_list",):
        try:
            r = S.post(B + path, timeout=60)
            L.append(f"POST {path}: {r.status_code} {r.headers.get('content-type')} {r.text[:1500]!r}")
        except Exception as e:
            L.append(f"POST {path}: {e!r}")
        time.sleep(2)
    (out / "report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L)[:20000])

if __name__ == "__main__":
    main()
