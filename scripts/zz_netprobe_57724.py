#!/usr/bin/env python3
# intent 57724: SFCC origin reachability + redirect/host probes from GitHub runner
import socket, ssl, time, json, re, sys

TARGETS_TCP = [
    ("104.161.234.80", [80, 443, 8443]),
    ("104.161.234.81", [80, 443, 8443]),
    ("104.161.234.82", [80, 443, 8443]),
    ("aazi-001.dx.commercecloud.salesforce.com", [80, 443]),
    ("production.web.brandbank.demandware.net", [80, 443]),
    ("production-web-brandbank.demandware.net", [80, 443]),
]

BASE_PATHS = [
    "/",
    "/on/demandware.store/Sites-seed-au-Site/en_AU/Home-Show",
    "/on/demandware.store/Sites-seed-au-Site/en_AU/Account-Show",
    "/on/demandware.store/Sites-seed-au-Site/en_AU/Account-Login",
    "/on/demandware.store/Sites-seed-au-Site/en_AU/EmarsysNewsletter",
    "/on/demandware.store/Sites-seed-au-Site/en_AU/Account-IsRegisteredCustomer",
    "/on/demandware.store/Sites-seed-au-Site/en_AU/Account-GetOrderStatus",
    "/on/demandware.store/Sites-seed-nz-Site/en_NZ/Home-Show",
    "/on/demandware.store/Sites-seed-nz-Site/en_NZ/Account-Show",
    "/on/demandware.store/Sites-seed-nz-Site/en_NZ/Account-Login",
    "/on/demandware.store/Sites-seed-nz-Site/en_NZ/EmarsysNewsletter",
    "/on/demandware.store/Sites-seed-nz-Site/en_NZ/Account-IsRegisteredCustomer",
    "/on/demandware.store/Sites-Site/default/ViewApplication-DisplayLogin",
    "/s/-/dw/data/v24_5/sites",
    "/s/seed-au/dw/shop/v24_5/products/100",
    "/on/demandware.servlet/dw/oidc/openid_connect_startlogin",
    "/favicon.ico",
]

ALT_HOST = "production.web.brandbank.demandware.net"
MAIN_HOST = "production-web-brandbank.demandware.net"
ALT_PATHS = [
    "/",
    "/on/demandware.store/Sites-seed-au-Site/en_AU/Home-Show",
    "/on/demandware.store/Sites-seed-au-Site/en_AU/Account-Show",
    "/s/-/dw/data/v24_5/sites",
    "/s/seed-au/dw/shop/v24_5/products/100",
]

def tcp(host, port, timeout=8):
    t0 = time.time()
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        peer = s.getpeername()[0]
        s.close()
        return {"ok": True, "peer": peer, "sec": round(time.time()-t0, 2)}
    except Exception as e:
        return {"ok": False, "err": str(e)[:120], "sec": round(time.time()-t0, 2)}

def raw_http(host_ip, port, sni, host_header, path, method="GET", body="",
             timeout=20, tls=True, extra_headers=None):
    t0 = time.time()
    out = {"ip": host_ip, "port": port, "sni": sni, "host": host_header,
           "path": path, "method": method}
    try:
        s = socket.create_connection((host_ip, port), timeout=timeout)
        if tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            s = ctx.wrap_socket(s, server_hostname=sni)
        hdrs = [
            f"{method} {path} HTTP/1.1",
            f"Host: {host_header}",
            "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language: en-AU,en;q=0.9",
            "Connection: close",
        ]
        if extra_headers:
            hdrs += [f"{k}: {v}" for k, v in extra_headers.items()]
        if body:
            hdrs.append(f"Content-Length: {len(body)}")
            hdrs.append("Content-Type: application/x-www-form-urlencoded")
        raw = ("\r\n".join(hdrs) + "\r\n\r\n" + body).encode()
        s.sendall(raw)
        data = b""
        while len(data) < 120000:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            data += chunk
        s.close()
        txt = data.decode("latin-1", "replace")
        head, _, respbody = txt.partition("\r\n\r\n")
        lines = head.split("\r\n")
        status = lines[0] if lines else ""
        hdict = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdict.setdefault(k.strip().lower(), []).append(v.strip())
        out.update({
            "ok": True, "sec": round(time.time()-t0, 2),
            "status_line": status,
            "code": int(status.split()[1]) if len(status.split()) > 1 and status.split()[1].isdigit() else None,
            "server": hdict.get("server", [""])[0],
            "location": hdict.get("location", [""])[0],
            "dwac": [c for c in hdict.get("set-cookie", []) if "dwac" in c.lower()][:4],
            "all_setcookie": hdict.get("set-cookie", [])[:4],
            "x_dw": {k: v for k, v in hdict.items() if k.startswith("x-dw") or ("dw" in k.lower() and "cookie" not in k)},
            "content_type": hdict.get("content-type", [""])[0],
            "body_len": len(respbody),
            "body_head": respbody[:600].replace("\r", " ").replace("\n", " "),
        })
        low = respbody.lower()
        out["tags"] = {
            "seed": "seed" in low,
            "seedheritage": "seedheritage" in low or "seed heritage" in low,
            "site_not_found": "site not found" in low,
            "email": len(re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", respbody)),
            "order": "order" in low,
            "account": "account" in low,
            "sfcc_err": ("demandware" in low and ("exception" in low or "error" in low)),
        }
        emails = re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", respbody)
        if emails:
            out["emails_sample"] = emails[:10]
    except Exception as e:
        out.update({"ok": False, "err": str(e)[:200], "sec": round(time.time()-t0, 2)})
    return out

def emit(kind, obj):
    print("PROBE57724 " + kind + " " + json.dumps(obj, ensure_ascii=False), flush=True)

def main():
    print("=== DNS ===", flush=True)
    for h in ["production-web-brandbank.demandware.net", "production.web.brandbank.demandware.net",
              "aazi-001.dx.commercecloud.salesforce.com"]:
        try:
            infos = socket.getaddrinfo(h, None)
            ips = sorted(set(x[4][0] for x in infos))
            emit("DNS", {"host": h, "ips": ips})
        except Exception as e:
            emit("DNS", {"host": h, "err": str(e)[:120]})

    print("=== TCP ===", flush=True)
    for h, ports in TARGETS_TCP:
        for p in ports:
            r = tcp(h, p)
            r.update({"host": h, "port": p})
            emit("TCP", r)

    print("=== ORIGIN .80 SNI/Host=production-web-brandbank.demandware.net ===", flush=True)
    any_origin_ok = False
    for path in BASE_PATHS:
        r = raw_http("104.161.234.80", 443, MAIN_HOST, MAIN_HOST, path)
        emit("ORIG80", r)
        if r.get("ok"):
            any_origin_ok = True

    print("=== ORIGIN .80 Host=production.web.brandbank.demandware.net ===", flush=True)
    for path in ALT_PATHS:
        r = raw_http("104.161.234.80", 443, MAIN_HOST, ALT_HOST, path)
        emit("ORIG80_ALTHOST", r)

    print("=== CF FRONT (production-web-brandbank.demandware.net) ===", flush=True)
    for path in ["/", "/on/demandware.store/Sites-seed-au-Site/en_AU/Home-Show"]:
        r = raw_http(MAIN_HOST, 443, MAIN_HOST, MAIN_HOST, path)
        emit("CFFRONT", r)

    print("=== ORIGIN .80 HTTP:80 ===", flush=True)
    for path in ["/", "/on/demandware.store/Sites-seed-au-Site/en_AU/Home-Show"]:
        r = raw_http("104.161.234.80", 80, None, MAIN_HOST, path, tls=False)
        emit("ORIG80_HTTP", r)
        if r.get("ok"):
            any_origin_ok = True

    print("=== OAUTH2 TOKEN POST ===", flush=True)
    r = raw_http("104.161.234.80", 443, MAIN_HOST, MAIN_HOST, "/s/-/dw/data/v24_5/oauth2/token",
                 method="POST", body="")
    emit("OAUTH_EMPTY", r)
    r = raw_http("104.161.234.80", 443, MAIN_HOST, MAIN_HOST, "/s/-/dw/data/v24_5/oauth2/token",
                 method="POST", body="client_id=51d2e3c4-8d2a-3405-abce-162222b9f604")
    emit("OAUTH_CID", r)

    print("=== FALLBACK .81 / .82 ===", flush=True)
    for ip in ["104.161.234.81", "104.161.234.82"]:
        r = raw_http(ip, 443, MAIN_HOST, MAIN_HOST, "/")
        emit("FALLBACK", r)
        r = raw_http(ip, 443, MAIN_HOST, MAIN_HOST,
                     "/on/demandware.store/Sites-seed-au-Site/en_AU/Home-Show")
        emit("FALLBACK", r)

    print("=== DONE any_origin_ok=%s ===" % any_origin_ok, flush=True)

if __name__ == "__main__":
    main()
