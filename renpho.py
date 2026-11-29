#!/usr/bin/env python3
"""Unofficial client for the Renpho Health cloud API (cloud.renpho.com).

Reads weight data of your main account through the "friends" feature of a
second (technical) account, so the main account never logs in from a script
and the phone app stays signed in.

No pip dependencies: python3 (stdlib) + openssl (AES-128-ECB).
Credentials: env RENPHO_EMAIL / RENPHO_PASSWORD, or a KEY=VALUE file (--env-file).

Usage:
  renpho.py login                 # log in and store the session
  renpho.py me                    # account details
  renpho.py devices               # devices + measurement table names
  renpho.py family                # family members
  renpho.py measure [--pages N] [--size N] [--bodycomp]
  renpho.py friends               # friends + their weight trend
  renpho.py friend-data           # friend's measurements as JSON (weight + body composition)
  renpho.py raw ENDPOINT 'JSON'   # any encrypted POST, e.g.:
      renpho.py raw RenphoHealth/centerUser/queryFamilyMemberList '{}'
"""
import argparse
import base64
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = "https://cloud.renpho.com"
# App AES key (unchanged since app 6.x, already public in other open source clients).
AES_KEY = "ed*wijdi$h6fe3ew"
AES_KEY_HEX = AES_KEY.encode().hex()
APP_VERSION = "7.10.1"
STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
                         "renpho-friends")
SESSION_FILE = os.environ.get("RENPHO_SESSION_FILE") or os.path.join(STATE_DIR, "session.json")

# Without these headers the server answers -114 "Decryption failed" (as of app 7.10.1).
BASE_HEADERS = {
    "Content-Type": "application/json",
    "TRACE_UUID": "1",
    "language": "en",
    "languageCode": "en",
    "appVersion": APP_VERSION,
    "platform": "android",
    "systemVersion": "14",
    "phone": "sdk_gphone64_x86_64",
    "area": "US",
    "userArea": "",
}

DEVICE_TYPES = ["00001","00002","00003","00006","00007","00008","00009","00010",
    "00011","00012","00015","00016","00024","00025","00026","00027","00029","00032",
    "00033","00034","00035","00036","00051","00054","00038","00044","00046","00048",
    "00023","00042","00043","00057","00045","00047","00049","00050","00053","00055",
    "00059","00052","00058","00061","00062","00063","00064","00065","00067","00060","00070"]

ENDPOINTS = {
    "login": "renpho-aggregation/user/login",
    "devices": "renpho-aggregation/device/count",
    "family": "RenphoHealth/centerUser/queryFamilyMemberList",
    "measure": "RenphoHealth/scale/queryAllMeasureDataList",
    "bodycomp": "RenphoHealth/scale/queryBodyCompositionMeasureData",
    "friends": "RenphoHealth/app/friend/friendsList",
    "friend_has": "RenphoHealth/app/friend/measure/has",
    "friend_model": "RenphoHealth/app/friend/measure/model",
    "friend_trend": "RenphoHealth/app/friend/measure/trendV2",
}
OK_CODES = {"0", 0, "101", 101, "200", 200, "20000", 20000}
# Body composition parameters accepted by friend/measure/trendV2 (besides "weight").
COMPOSITION_PARAMS = ("bodyfat", "water", "muscle", "bone", "visfat", "bmr", "bmi")


def die(msg, code=1):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def aes_encrypt(plaintext: str) -> str:
    p = subprocess.run(["openssl", "enc", "-aes-128-ecb", "-K", AES_KEY_HEX, "-nosalt"],
                       input=plaintext.encode(), capture_output=True)
    if p.returncode:
        raise RuntimeError(f"openssl encrypt failed: {p.stderr.decode()[:200]}")
    return base64.b64encode(p.stdout).decode()


def aes_decrypt(b64: str) -> str:
    ct = base64.b64decode(b64)
    p = subprocess.run(["openssl", "enc", "-d", "-aes-128-ecb", "-K", AES_KEY_HEX, "-nosalt"],
                       input=ct, capture_output=True)
    if p.returncode:
        raise RuntimeError(f"openssl decrypt failed: {p.stderr.decode()[:200]}")
    return p.stdout.decode()


def enc_payload(obj) -> dict:
    return {"encryptData": aes_encrypt(json.dumps(obj, separators=(",", ":")))}


def dec_data(v):
    if isinstance(v, str) and v:
        try:
            return json.loads(aes_decrypt(v))
        except Exception:
            return v
    return v


def utc_offset_hours() -> int:
    """Local UTC offset in whole hours (used as "timeZone" in friend payloads)."""
    return int(time.localtime().tm_gmtoff // 3600)


def tz_headers():
    h = {"timeZone": f"{utc_offset_hours():+d}"}
    zone = os.environ.get("TZ")
    if not zone:
        try:
            zone = os.path.realpath("/etc/localtime").split("zoneinfo/", 1)[1]
        except (OSError, IndexError):
            zone = "UTC"
    h["zoneId"] = zone
    return h


def load_state():
    try:
        with open(SESSION_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(SESSION_FILE), mode=0o700, exist_ok=True)
    tmp = SESSION_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SESSION_FILE)


def device_id():
    """Random app device id, generated once and kept in the session file."""
    state = load_state()
    if not state.get("devId"):
        state["devId"] = uuid.uuid4().hex.upper()
        save_state(state)
    return state["devId"]


def credentials(args):
    if args.env_file and not (os.environ.get("RENPHO_EMAIL") and os.environ.get("RENPHO_PASSWORD")):
        with open(os.path.expanduser(args.env_file)) as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, _, v = line.partition("=")
                    os.environ.setdefault(k.strip(), v.strip().strip("'\""))
    email, password = os.environ.get("RENPHO_EMAIL"), os.environ.get("RENPHO_PASSWORD")
    if not email or not password:
        die("missing credentials: export RENPHO_EMAIL and RENPHO_PASSWORD or use --env-file")
    return email, password


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # API redirects must never forward authentication or the login body.
        return None


def api_post(path, payload, session=None):
    headers = dict(BASE_HEADERS, devId=device_id(), **tz_headers())
    if session:
        headers["token"] = session["token"]
        headers["userId"] = str(session["userId"])
    try:
        body = json.dumps(enc_payload(payload)).encode()
    except RuntimeError as e:
        die(str(e))
    req = urllib.request.Request(f"{BASE}/{path}", data=body, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(NoRedirects()).open(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        die(f"HTTP {e.code}: {e.read()[:200]!r}")
    except urllib.error.URLError as e:
        die(f"network: {e}")


def not_ok(resp):
    return resp.get("code") not in OK_CODES


def do_login(args):
    email, password = credentials(args)
    payload = {
        "questionnaire": {},
        "login": {
            "areaCode": "US", "password": password, "appRevision": APP_VERSION,
            "cellphoneType": BASE_HEADERS["phone"], "systemType": BASE_HEADERS["systemVersion"],
            "email": email, "platform": "android",
        },
        "bindingList": {"deviceTypes": DEVICE_TYPES},
    }
    resp = api_post(ENDPOINTS["login"], payload)
    if not_ok(resp):
        die(f"login rejected: code={resp.get('code')} {resp.get('msg') or resp.get('message')}")
    login = (dec_data(resp["data"]) or {}).get("login", {})
    if not login.get("token"):
        die("no token in login response")
    state = load_state()
    state.update(token=login["token"], userId=login["id"],
                 savedAt=datetime.datetime.now().isoformat(timespec="seconds"))
    save_state(state)
    return login


def load_session():
    state = load_state()
    return state if state.get("token") and state.get("userId") else None


def my_user_id(args):
    sess = load_session()
    return sess["userId"] if sess else do_login(args)["id"]


def call(path, payload, args):
    """POST with the stored session; on error logs in again once and retries."""
    session = load_session()
    if not session:
        do_login(args)
        session = load_session()
    resp = api_post(path, payload, session)
    if not_ok(resp):
        do_login(args)
        resp = api_post(path, payload, load_session())
    if not_ok(resp):
        die(f"API error: code={resp.get('code')} {resp.get('msg') or resp.get('message')}")
    return dec_data(resp.get("data"))


def extract_records(d):
    if isinstance(d, list):
        return d
    if isinstance(d, dict):
        for k in ("list", "data", "records", "measurements"):
            if isinstance(d.get(k), list):
                return d[k]
        if any(k in d for k in ("weight", "timeStamp")):
            return [d]
    return []


def out(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def cmd_me(args):
    login = do_login(args)
    keep = ("id", "email", "firstName", "lastName", "gender", "height", "weight",
            "weightGoal", "measureLastTime", "measureLastWeight", "area", "createdAt")
    out({k: login.get(k) for k in keep})


def cmd_devices(args):
    out(call(ENDPOINTS["devices"], {"deviceTypes": []}, args))


def cmd_family(args):
    out(call(ENDPOINTS["family"], {}, args))


def cmd_measure(args):
    """Own measurements of the logged-in account (paginated, all tables)."""
    uid = my_user_id(args)
    tables = [f"measurements_info_{int(uid) % 24}"]
    try:
        dev = call(ENDPOINTS["devices"], {"deviceTypes": []}, args)
        t = [x.get("tableName") for x in ((dev or {}).get("scale") or []) if x.get("tableName")]
        if t:
            tables = t
    except SystemExit:
        pass
    path = ENDPOINTS["bodycomp"] if args.bodycomp else ENDPOINTS["measure"]
    allrecs = []
    for table in tables:
        for page in range(1, args.pages + 1):
            req = {"pageNum": page, "pageSize": args.size, "userIds": [str(uid)], "tableName": table}
            recs = extract_records(call(path, req, args))
            allrecs.extend(recs)
            if len(recs) < args.size:
                break
    allrecs.sort(key=lambda m: m.get("timeStamp") or 0)
    out(allrecs)
    print(f"# {len(allrecs)} records", file=sys.stderr)


def friend_list(args):
    fl = call(ENDPOINTS["friends"], {"userId": str(my_user_id(args)), "pageNum": 1, "pageSize": 50}, args)
    return fl.get("list", []) if isinstance(fl, dict) else []


def friend_trend(args, friend_id, param, time_type, end_time=0):
    t = call(ENDPOINTS["friend_trend"],
             {"rhFriendId": str(friend_id), "timeZone": utc_offset_hours(), "param": param,
              "sourceDataType": "", "timeType": time_type, "endTime": end_time}, args)
    return t.get("list", []) if isinstance(t, dict) else []


def cmd_friends(args):
    """List friends, their weight summary and trend (JSON lines)."""
    friends = friend_list(args)
    print(f"# friends: {len(friends)}", file=sys.stderr)
    for f in friends:
        fid = f.get("userId")
        print(json.dumps({"userId": fid, "accountName": f.get("accountName"),
                          "email": f.get("email"), "since": f.get("createTime")},
                         ensure_ascii=False))
        stats = call(ENDPOINTS["friend_model"], {"rhFriendId": str(fid), "param": args.param}, args)
        print(json.dumps({"stats": stats}, ensure_ascii=False))
        for r in friend_trend(args, fid, args.param, args.time_type):
            print(json.dumps({"day": r.get("groupDay"), "timeStamp": r.get("timeStamp"),
                              args.param: r.get("value")}, ensure_ascii=False))


def cmd_friend_data(args):
    """One friend's measurements as a JSON array, one record per day:
    {"day", "timeStamp", "weight", "bodyfat", ...}. Composition fields appear
    only on days when the scale measured them."""
    fid = args.friend
    if not fid:
        friends = friend_list(args)
        if len(friends) != 1:
            die(f"expected exactly 1 friend, found {len(friends)}; pass --friend USER_ID")
        fid = friends[0]["userId"]
    days = {}
    for r in friend_trend(args, fid, "weight", args.time_type, args.end_time):
        w = r.get("value")
        if isinstance(w, (int, float)) and w > 0 and r.get("groupDay"):
            days[r["groupDay"]] = {"day": r["groupDay"], "timeStamp": r.get("timeStamp"), "weight": w}
    if not args.weight_only:
        for param in COMPOSITION_PARAMS:
            for r in friend_trend(args, fid, param, args.time_type, args.end_time):
                v, day = r.get("value"), r.get("groupDay")
                if day in days and isinstance(v, (int, float)) and v > 0:
                    days[day][param] = v
    recs = sorted(days.values(), key=lambda m: m.get("timeStamp") or 0)
    out({"friendId": str(fid), "timeType": args.time_type, "records": recs})
    print(f"# {len(recs)} records", file=sys.stderr)


def cmd_login(args):
    login = do_login(args)
    out({"userId": login.get("id"), "email": login.get("email"), "sessionFile": SESSION_FILE})


def cmd_raw(args):
    out(call(args.endpoint, json.loads(args.json), args))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env-file", help="KEY=VALUE file with RENPHO_EMAIL / RENPHO_PASSWORD")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("login", cmd_login), ("me", cmd_me), ("devices", cmd_devices),
                     ("family", cmd_family)):
        sub.add_parser(name).set_defaults(fn=fn)
    p = sub.add_parser("measure", help="own measurements of the logged-in account")
    p.add_argument("--pages", type=int, default=10)
    p.add_argument("--size", type=int, default=50)
    p.add_argument("--bodycomp", action="store_true")
    p.set_defaults(fn=cmd_measure)
    p = sub.add_parser("friends", help="friends + trend of one parameter")
    p.add_argument("--param", default="weight", help="weight | " + " | ".join(COMPOSITION_PARAMS))
    p.add_argument("--time-type", default="WEEK", dest="time_type", help="WEEK | MONTH")
    p.set_defaults(fn=cmd_friends)
    p = sub.add_parser("friend-data", help="friend's measurements as JSON")
    p.add_argument("--friend", help="friend userId (default: the only friend)")
    p.add_argument("--time-type", default="MONTH", dest="time_type", help="WEEK | MONTH")
    p.add_argument("--end-time", type=int, default=0, dest="end_time",
                   help="end of the window, unix timestamp in seconds (0 = latest)")
    p.add_argument("--weight-only", action="store_true", help="skip body composition calls")
    p.set_defaults(fn=cmd_friend_data)
    p = sub.add_parser("raw", help="any encrypted POST")
    p.add_argument("endpoint")
    p.add_argument("json")
    p.set_defaults(fn=cmd_raw)
    args = ap.parse_args()
    if not shutil.which("openssl"):
        die("openssl not found in PATH")
    args.fn(args)


if __name__ == "__main__":
    main()
