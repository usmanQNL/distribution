#!/usr/bin/env python3
# intent 57724 round2: aazi-001 sandbox reachable from runner -> HTTPS probes
import socket, ssl, time, json, re

def raw_http(host, port, sni, host_header, path, method="GET", body="", timeout=10, tls=True):
    t0 = time.time()
    out = {"host_lookup": host, "port": port, "sni": sni, "hdr_host": host_header, "path": path, "method": method}
    try:
        s = socket.create_connection((host, port), timeout=timeout)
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
            "Connection: close",
        ]
        if body:
            hdrs += [f"Content-Length: {len(body)}", "Content-Type: application/x-www-form-urlencoded"]
        s.sendall(("\r\n".join(hdrs) + "\r\n\r\n" + body).encode())
        data = b""
        while len(data) < 120000:
            try:
                ch = s.recv(65536)
            except socket.timeout:
                break
            if not ch:
                break
            data += ch
        s.close()
        txt = data.decode("latin-1", "replace")
        head, _, respbody = txt.partition("\r\n\r\n")
        lines = head.split("\r\n")
        st = lines[0] if lines else ""
        hd = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hd.setdefault(k.strip().lower(), []).append(v.strip())
        out.update({
            "ok": True, "sec": round(time.time()-t0, 2), "status_line": st,
            "code": int(st.split()[1]) if len(st.split()) > 1 and st.split()[1].isdigit() else None,
            "server": hd.get("server", [""])[0],
            "location": hd.get("location", [""])[0],
            "dwac": [c for c in hd.get("set-cookie", []) if "dwac" in c.lower()][:4],
            "all_setcookie": hd.get("set-cookie", [])[:4],
            "x_dw": {k: v for k, v in hd.items() if k.startswith("x-dw") or ("dw" in k.lower() and "cookie" not in k)},
            "content_type": hd.get("content-type", [""])[0],
            "body_len": len(respbody),
            "body_head": respbody[:600].replace("\r", " ").replace("\n", " "),
        })
        low = respbody.lower()
        emails = re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", respbody)
        out["tags"] = {
            "seed": "seed" in low,
            "seedheritage": "seedheritage" in low or "seed heritage" in low,
            "site_not_found": "site not found" in low,
            "email_cnt": len(emails),
            "order": "order" in low,
            "account": "account" in low,
            "sfcc": "demandware" in low,
        }
        if emails:
            out["emails_sample"] = emails[:10]
    except Exception as e:
        out.update({"ok": False, "err": str(e)[:200], "sec": round(time.time()-t0, 2)})
    return out

def tcp(host, port, timeout=6):
    t0 = time.time()
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        peer = s.getpeername()[0]
        s.close()
        return {"ok": True, "peer": peer, "sec": round(time.time()-t0, 2), "host": host, "port": port}
    except Exception as e:
        return {"ok": False, "err": str(e)[:120], "sec": round(time.time()-t0, 2), "host": host, "port": port}

def emit(kind, obj):
    print("PROBE57724B " + kind + " " + json.dumps(obj, ensure_ascii=False), flush=True)

AZ = "aazi-001.dx.commercecloud.salesforce.com"

def main():
    for h in ["staging-web-brandbank.demandware.net", "development-web-brandbank.demandware.net"]:
        try:
            ips = sorted(set(x[4][0] for x in socket.getaddrinfo(h, None)))
            emit("DNS", {"host": h, "ips": ips})
            emit("TCP", tcp(h, 443, 6))
        except Exception as e:
            emit("DNS", {"host": h, "err": str(e)[:120]})

    paths = [
        "/",
        "/on/demandware.store/Sites-Site/default/ViewApplication-DisplayLogin",
        "/on/demandware.store/Sites-seed-au-Site/en_AU/Home-Show",
        "/on/demandware.store/Sites-seed-au-Site/en_AU/Account-Show",
        "/on/demandware.store/Sites-seed-au-Site/en_AU/Account-IsRegisteredCustomer",
        "/on/demandware.store/Sites-seed-nz-Site/en_NZ/Home-Show",
        "/s/-/dw/data/v24_5/sites",
        "/s/seed-au/dw/shop/v24_5/products/100",
        "/on/demandware.servlet/dw/oidc/openid_connect_startlogin",
    ]
    for p in paths:
        emit("AZ", raw_http(AZ, 443, AZ, AZ, p, timeout=10))

    emit("AZ_HTTP80", raw_http(AZ, 80, None, AZ, "/", tls=False, timeout=10))

    # Host-spoof against the same reachable AWS IPs with production hostname
    for p in ["/", "/on/demandware.store/Sites-seed-au-Site/en_AU/Home-Show"]:
        emit("AZ_HOSTPROD", raw_http(AZ, 443, AZ, "production-web-brandbank.demandware.net", p, timeout=10))

    print("=== DONE2 ===", flush=True)

if __name__ == "__main__":
    main()
