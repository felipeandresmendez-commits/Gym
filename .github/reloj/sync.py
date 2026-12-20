#!/usr/bin/env python3
"""Baja los datos del reloj Garmin (Personal API oficial) y los deja cifrados en reloj.json para Gym Log.

Corre a diario en GitHub Actions (.github/workflows/reloj.yml). También sirve local:
  GARMIN_KEY=... WATCH_PASS=... python3 .github/reloj/sync.py reloj.json [días]

- GARMIN_KEY: key personal de Garmin (secreto del repo). WATCH_PASS: clave que la app usa para descifrar.
- Cifrado: PBKDF2-SHA256 (200.000 iteraciones) + AES-256-GCM. En el repo público solo queda texto cifrado.
- No guarda ubicaciones GPS: solo fecha, tipo, duración, calorías y frecuencia cardíaca.
"""
import base64, json, os, subprocess, sys, time
from datetime import date, timedelta

HOST = "https://personal.connectapi.garmin.com"
_TOK = None


def token():
    global _TOK
    if _TOK:
        return _TOK
    key = os.environ.get("GARMIN_KEY") or open(os.path.expanduser("~/.garmin_personal_key")).read()
    out = subprocess.run(["curl", "-s", "-m", "30", "-X", "POST",
                          HOST + "/personalapitoken-service/personal-api/personal-api-key/token",
                          "-H", "Authorization: ApiKey " + key.strip()], capture_output=True, text=True).stdout.strip()
    if len(out) < 100 or out.startswith("{"):
        sys.exit("No se pudo obtener el token de Garmin (¿venció la key?). Crea una nueva en Garmin Connect.")
    _TOK = out
    return out


def encrypt(obj, pw):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives import hashes
    salt, iv, it = os.urandom(16), os.urandom(12), 200000
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=it).derive(pw.strip().lower().encode())
    ct = AESGCM(key).encrypt(iv, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode(), None)
    b = lambda x: base64.b64encode(x).decode()
    return {"v": 1, "it": it, "s": b(salt), "i": b(iv), "d": b(ct)}


def get(path):
    out = subprocess.run(["curl", "-s", "-m", "60", "-H", "Authorization: Bearer " + token(), HOST + path],
                         capture_output=True, text=True).stdout
    try:
        return json.loads(out)
    except ValueError:
        return None


def windows(a, b, n=28):
    while a <= b:
        e = min(b, a + timedelta(days=n - 1))
        yield a, e
        a = e + timedelta(days=1)


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "reloj.json"
    days = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    end = date.today() - timedelta(days=1)          # hoy está incompleto
    start = end - timedelta(days=days - 1)
    D = {}
    row = lambda d: D.setdefault(d, {"d": d})

    for a, b in windows(start, end):
        s = get(f"/usersummary-service/v2/dailysummaries?startDate={a}&endDate={b}") or {}
        for x in s.get("data", []):
            r = row(x["calendarDate"])
            mv, cal, hr = x.get("movement") or {}, x.get("calories") or {}, x.get("heartRate") or {}
            im, st, bb = x.get("intensityMinutes") or {}, x.get("stress") or {}, x.get("bodyBattery") or {}
            r.update(steps=(mv.get("steps") or {}).get("value"), kcal=cal.get("burnedTotal"), akcal=cal.get("burnedActive"),
                     rhr=hr.get("restingValue"), im=(im.get("moderate") or 0) + 2 * (im.get("vigorous") or 0),
                     stress=st.get("avgLevel"), bbHi=bb.get("maxValue"), bbLo=bb.get("minValue"))
        for x in get(f"/sleep-service/sleep/dailySleepSummariesByDate?startDate={a}&endDate={b}") or []:
            if not x.get("sleepTimeSeconds"):
                continue
            r = row(x["calendarDate"])
            r.update(sleep=round(x["sleepTimeSeconds"] / 60), deep=round((x.get("deepSleepSeconds") or 0) / 60),
                     rem=round((x.get("remSleepSeconds") or 0) / 60),
                     sleepScore=((x.get("sleepScores") or {}).get("overall") or {}).get("value"))
        hrv = get(f"/hrv-service/hrv/daily/{a}/{b}") or {}
        for x in hrv.get("hrvSummaries", []) if isinstance(hrv, dict) else []:
            r = row(x["calendarDate"])
            r.update(hrv=x.get("lastNightAvg"), hrvW=x.get("weeklyAvg"), hrvSt=x.get("status"))
            bl = x.get("baseline") or {}
            if bl:
                r.update(hrvLo=bl.get("balancedLow"), hrvHi=bl.get("balancedUpper"))

    rows = [D[k] for k in sorted(D) if any(v is not None for kk, v in D[k].items() if kk != "d")]

    acts = []
    for x in get(f"/activitylist-service/activities/search/activities?start=0&limit=100&startDate={start}&endDate={end + timedelta(days=1)}") or []:
        t = (x.get("activityType") or {}).get("typeKey")
        a = {"id": x.get("activityId"), "d": (x.get("startTimeLocal") or "")[:10], "t": t,
             "min": round((x.get("duration") or 0) / 60), "kcal": x.get("calories"),
             "hr": x.get("averageHR"), "hrMax": x.get("maxHR")}
        if x.get("distance"):
            a["km"] = round(x["distance"] / 1000, 2)
        if t == "strength_training":
            a.update(sets=x.get("totalSets"), reps=x.get("totalReps"))
        acts.append(a)

    zones = get("/biometric-service/heartRateZones/v2") or []
    z = next((q for q in zones if q.get("sport") == "DEFAULT"), zones[0] if zones else {})
    fa = get(f"/fitnessage-service/fitnessage/v2/{end}") or {}

    watch = {"src": "Garmin", "upd": int(time.time() * 1000), "from": str(start), "to": str(end),
             "days": rows, "acts": sorted(acts, key=lambda q: q["d"]),
             "maxHR": z.get("maxHeartRateUsed"),
             "zones": [z.get(f"zone{i}Floor") for i in range(1, 6)] if z else None,
             "fitAge": round(fa["fitnessAge"], 1) if fa.get("fitnessAge") else None,
             "age": fa.get("chronologicalAge")}
    now = int(time.time() * 1000)
    steps = [{"d": r["d"], "n": r["steps"], "u": now, "src": "garmin"} for r in rows if r.get("steps")]
    if not rows:
        sys.exit("Garmin no devolvió datos; no se actualiza el archivo.")
    out = {"steps": steps, "watch": watch}
    pw = os.environ.get("WATCH_PASS")
    if not pw:
        sys.exit("Falta WATCH_PASS: no se escribe nada sin cifrar.")
    json.dump(encrypt(out, pw), open(path, "w"))
    print(f"Listo: {path} · {len(rows)} días · {len(steps)} con pasos · {len(acts)} actividades · {start} → {end}")

if __name__ == "__main__":
    main()
