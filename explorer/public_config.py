"""Validate standalone deployment inputs and render optional ingress assets."""
from __future__ import annotations

import ipaddress
import hashlib
import json
from pathlib import Path
import re

from endpoint import endpoint

GIB = 1024**3
CONFIG_SCHEMA = "usdb-public-config:v1"
IMAGE_SCHEMA = "usdb-public-service-images:v1"
HASH = re.compile(r"0x[0-9a-fA-F]{64}")
DIGEST_IMAGE = re.compile(r"[a-z0-9./_-]+@sha256:[0-9a-f]{64}")


def read_json(path):
    """Reject duplicate keys instead of silently accepting a different configuration."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(), object_pairs_hook=unique)


def fields(value, required, optional=()):
    """Catch misspelled settings before preparing persistent resources."""
    if not isinstance(value, dict) or set(value) - set(required) - set(optional) or set(required) - set(value):
        raise ValueError(f"invalid configuration fields; required={sorted(required)}, optional={sorted(optional)}")


ESPLORA_FEATURES = ("transactions", "utxos", "mempool")


def validate_esplora(source, *, local):
    fields(source, {"url"}, ESPLORA_FEATURES)
    base = endpoint(source["url"])
    if base.path not in ("", "/", "/api", "/api/") or any(c in source["url"] for c in "?#"):
        raise ValueError("Esplora requires an origin or /api base")
    if local:
        if base.scheme != "http" or base.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("local-node Esplora requires HTTP loopback")
    elif base.scheme != "https":
        raise ValueError("external Esplora requires HTTPS")
    switches = [source.get(key, True) for key in ESPLORA_FEATURES]
    if any(type(value) is not bool for value in switches) or not any(switches):
        raise ValueError("Esplora requires boolean switches and at least one enabled capability")


def image_lock(root):
    """Release builds pin first-party image digests; source checkouts build them locally."""
    value = read_json(root / "assets/images.lock.json")
    required = {"backend", "frontend", "postgres", "redis", "nginx", "go"}
    if (value.get("schema_version") != IMAGE_SCHEMA or not isinstance(value.get("qualified_for_public_exposure"), bool)
            or not required.issubset(value.get("images", {})) or set(value.get("images", {})) - required - {"gateway", "node"}):
        raise ValueError("invalid public service image lock")
    for item in value["images"].values():
        if not isinstance(item, dict) or not DIGEST_IMAGE.fullmatch(str(item.get("reference", ""))):
            raise ValueError("every public service image must be pinned by digest")
    if value["images"]["frontend"].get("build_from_source") and "node" not in value["images"]:
        raise ValueError("source frontend builds require a frozen Node image")
    return value


def security_enforcement(network, requested=None):
    """Keep findings advisory on testnet; never let a mainnet request weaken enforcement."""
    if requested not in {None, "strict", "report-only"}:
        raise ValueError("security enforcement must be strict or report-only")
    if re.fullmatch(r"usdb-testnet-v[0-9]+", str(network)):
        return requested or "report-only"
    if re.fullmatch(r"usdb-mainnet-v[0-9]+", str(network)):
        if requested == "report-only":
            raise ValueError("mainnet security enforcement must remain strict")
        return "strict"
    raise ValueError("unsupported network security policy")


def ipv6_binding(value, exposure):
    """Validate an optional bundled IPv6 listener without widening private exposure."""
    if not isinstance(value, str):
        raise ValueError("bind_address_ipv6 must be an IPv6 address without brackets or a zone ID")
    try:
        address = ipaddress.IPv6Address(value)
    except ValueError:
        raise ValueError("bind_address_ipv6 must be an IPv6 address without brackets or a zone ID") from None
    if address.scope_id or address.ipv4_mapped or address.is_multicast or address.is_link_local:
        raise ValueError("bind_address_ipv6 must be unicast, loopback or ::; scoped and IPv4-mapped addresses are unsupported")
    if exposure == "private" and not address.is_loopback:
        raise ValueError("private deployments must bind IPv6 loopback (::1)")
    return str(address)


def load_config(path, kit):
    """Normalize one private configuration without reading a node installation."""
    return normalize_config(read_json(path), kit)


def normalize_config(value, kit):
    """Apply the same defaults and checks to a disposable in-memory draft."""
    fields(value, {"schema_version", "deployment_id", "network", "rpc", "ingress"}, {"resources", "faucet", "sourcedao_url", "anchors", "trends", "bitcoin", "bitcoin_addresses"})
    if value.get("sourcedao_url"):
        endpoint(value["sourcedao_url"], origin=True)
        value["sourcedao_url"] = value["sourcedao_url"].rstrip("/")
    elif "sourcedao_url" in value and value["sourcedao_url"] != "":
        raise ValueError("sourcedao_url must be an HTTP(S) origin or an empty string")
    from faucet_config import validate_faucet
    validate_faucet(value)
    if value["schema_version"] != CONFIG_SCHEMA or not re.fullmatch(r"[a-z][a-z0-9-]{1,47}", str(value["deployment_id"])):
        raise ValueError("invalid public configuration schema or deployment_id")
    if not re.fullmatch(r"usdb-testnet-v[0-9]+", str(value["network"])):
        raise ValueError("select a supported USDB testnet network")
    if not (kit / "networks" / (value["network"] + ".json")).is_file():
        raise ValueError("network is not included in this release; testnet-v1 requires a fresh Explorer deployment after the network reset")
    identity = read_json(kit / "networks" / (value["network"] + ".json"))
    if (identity.get("bundle_id") != value["network"] or type(identity.get("chain_id")) is not int
            or type(identity.get("network_id")) is not int or not HASH.fullmatch(str(identity.get("genesis_block_hash", "")))):
        raise ValueError("invalid frozen network identity")
    rpc = value["rpc"]
    fields(rpc, set(), {"mode", "read_url", "trace_url", "broadcast_url", "reference_url", "historical_block", "transaction", "indexer_url"})
    # Missing mode preserves the original externally reachable RPC contract on upgrade.
    rpc.setdefault("mode", "external")
    if rpc["mode"] not in {"external", "local-node"}:
        raise ValueError("rpc.mode must be external or local-node")
    if rpc["mode"] == "local-node":
        rpc.setdefault("read_url", "http://127.0.0.1:8545")
        rpc.setdefault("indexer_url", "http://127.0.0.1:28020")
    if "read_url" not in rpc:
        raise ValueError("rpc.read_url is required for external RPC mode")
    rpc.setdefault("trace_url", rpc["read_url"])
    rpc.setdefault("broadcast_url", rpc["read_url"])
    for key in ("read_url", "trace_url", "broadcast_url", "reference_url"):
        if key in rpc:
            parsed = endpoint(rpc[key])
            if rpc["mode"] == "local-node" and key != "reference_url":
                if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
                    raise ValueError(f"local-node {key} must use an HTTP loopback endpoint")
    # The BTC-side view is optional for existing external deployments. Its failure never downgrades chain preflight.
    if rpc.get("indexer_url") is not None:
        indexer = endpoint(rpc["indexer_url"])
        if rpc["mode"] == "local-node" and (indexer.scheme != "http" or indexer.hostname not in {"127.0.0.1", "localhost", "::1"}):
            raise ValueError("local-node indexer_url must use an HTTP loopback endpoint")
    if "trends" in value:
        trends = value["trends"]
        fields(trends, {"enabled"})
        if type(trends["enabled"]) is not bool or (trends["enabled"] and value["network"] != "usdb-testnet-v1"):
            raise ValueError("trends.enabled requires a boolean and testnet-v1 when enabled")
    if "anchors" in value:
        anchors = value["anchors"]
        fields(anchors, {"enabled"}, {"bitcoin_url", "auth_file"})
        if type(anchors["enabled"]) is not bool:
            raise ValueError("anchors.enabled must be a boolean")
        if anchors["enabled"] and (not rpc.get("indexer_url") or value["network"] != "usdb-testnet-v1"):
            raise ValueError("anchors require testnet-v1 and a private indexer_url")
    else:
        anchors = {}
    addresses = value.get("bitcoin_addresses", {})
    fields(addresses, set(), {"miner_passes", "balance_history_url", "esplora"})
    if addresses and (value["network"] != "usdb-testnet-v1" or identity.get("btc_network_id") != "btc-mainnet"):
        raise ValueError("bitcoin_addresses requires testnet-v1 with Bitcoin mainnet")
    passes = addresses.get("miner_passes", False)
    if type(passes) is not bool or (passes and not rpc.get("indexer_url")):
        raise ValueError("bitcoin_addresses.miner_passes requires a boolean and a private indexer_url when enabled")
    if "esplora" in addresses:
        validate_esplora(addresses["esplora"], local=rpc["mode"] == "local-node")
    if "balance_history_url" in addresses:
        bh = endpoint(addresses["balance_history_url"], origin=True)
        if rpc["mode"] == "local-node":
            if bh.scheme != "http" or bh.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("local-node balance_history_url must use HTTP loopback")
        elif bh.scheme != "https":
            raise ValueError("external balance_history_url requires HTTPS")
    bitcoin = value.get("bitcoin", {"enabled": False})
    fields(bitcoin, {"enabled"}, {"bitcoin_url", "auth_file"})
    if type(bitcoin["enabled"]) is not bool or (bitcoin["enabled"] and
            (value["network"] != "usdb-testnet-v1" or identity.get("btc_network_id") != "btc-mainnet")):
        raise ValueError("bitcoin.enabled requires a boolean and testnet-v1 with Bitcoin mainnet")
    # One dedicated Core account, whether used by anchors, browsing or both.
    sources = [section for section in (anchors, bitcoin) if "bitcoin_url" in section or "auth_file" in section]
    if len(sources) > 1 or (bitcoin["enabled"] and not sources):
        raise ValueError("configure exactly one Bitcoin source for browsing")
    for section in sources:
        if not section["enabled"] or not isinstance(section.get("auth_file"), str):
            raise ValueError("Bitcoin access requires an enabled section and an auth_file")
        btc = endpoint(section.get("bitcoin_url"), origin=True)
        if rpc["mode"] == "local-node":
            if btc.scheme != "http" or btc.hostname not in {"127.0.0.1", "::1", "localhost"}:
                raise ValueError("local-node bitcoin_url must use HTTP loopback")
        elif btc.scheme != "https":
            raise ValueError("external bitcoin_url requires HTTPS")
        auth = Path(section["auth_file"])
        if (not auth.is_absolute() or not re.fullmatch(r"/[a-zA-Z0-9._/-]+", str(auth))
                or auth.is_symlink() or not auth.is_file() or not 0 < auth.stat().st_size <= 1024):
            raise ValueError("Bitcoin auth_file must be an absolute path to a small regular credential file")
    if "historical_block" in rpc and (type(rpc["historical_block"]) is not int or rpc["historical_block"] < 0):
        raise ValueError("historical_block must be a nonnegative integer")
    if "transaction" in rpc and not HASH.fullmatch(str(rpc["transaction"])):
        raise ValueError("transaction must be an existing mined transaction hash")
    ingress = value["ingress"]
    fields(ingress, {"mode", "explorer_url"}, {"bind_address", "bind_address_ipv6", "web_port", "gateway_port", "http_port", "https_port", "tls", "exposure", "faucet_port", "client_preview"})
    if type(ingress.get("client_preview", False)) is not bool:
        raise ValueError("ingress.client_preview must be a boolean")
    if ingress.get("client_preview") and value["network"] != "usdb-testnet-v1":
        raise ValueError("client_preview requires usdb-testnet-v1")
    if ingress["mode"] not in {"external", "bundled"}:
        raise ValueError("ingress.mode must be external or bundled")
    ingress.setdefault("exposure", "private")
    if ingress["exposure"] not in {"private", "public"}:
        raise ValueError("ingress.exposure must be private or public")
    origin = endpoint(ingress["explorer_url"], origin=True)
    ingress["explorer_url"] = ingress["explorer_url"].rstrip("/")
    ingress.setdefault("bind_address", "127.0.0.1")
    address = ipaddress.ip_address(ingress["bind_address"])
    if address.version != 4:
        raise ValueError("bind_address must be IPv4; use bind_address_ipv6 for an additional bundled IPv6 listener")
    if ingress["exposure"] == "private" and not address.is_loopback:
        raise ValueError("private deployments must bind loopback")
    if ingress["mode"] == "external" and not address.is_loopback:
        raise ValueError("external ingress requires loopback bindings behind the operator's proxy")
    if "bind_address_ipv6" in ingress:
        if ingress["mode"] != "bundled":
            raise ValueError("bind_address_ipv6 is only supported by bundled ingress; configure IPv6 in your external proxy")
        ingress["bind_address_ipv6"] = ipv6_binding(ingress["bind_address_ipv6"], ingress["exposure"])
    if ingress["exposure"] == "public":
        if origin.scheme != "https" and security_enforcement(value["network"]) == "strict":
            raise ValueError("public exposure requires HTTPS")
        if security_enforcement(value["network"]) == "strict" and not image_lock(kit)["qualified_for_public_exposure"]:
            raise ValueError("strict public exposure requires qualified release images")
    for key, default in {"web_port": 28080, "gateway_port": 28081, "http_port": 28080, "https_port": 28443}.items():
        ingress.setdefault(key, default)
        if type(ingress[key]) is not int or not 1 <= ingress[key] <= 65535:
            raise ValueError(f"invalid ingress port: {key}")
    ports = [ingress["web_port"], ingress["gateway_port"]] if ingress["mode"] == "external" else [ingress["http_port"]]
    if value.get("faucet", {}).get("enabled"):
        ingress.setdefault("faucet_port", 28083)
        if type(ingress["faucet_port"]) is not int or not 1 <= ingress["faucet_port"] <= 65535:
            raise ValueError("invalid ingress port: faucet_port")
        if ingress["mode"] == "external":
            ports.append(ingress["faucet_port"])
    if ingress["mode"] == "bundled" and origin.scheme == "https":
        ports.append(ingress["https_port"])
        tls = ingress.get("tls", {})
        fields(tls, {"certificate_dir"})
        cert_dir = Path(tls["certificate_dir"]).expanduser().resolve()
        if any(c in str(cert_dir) for c in "$:\n\r"):
            raise ValueError("certificate paths cannot contain $, colon or newlines")
        # Mount the directory, not individual inodes, so atomic certificate replacement works on reload.
        for name in ("fullchain.pem", "privkey.pem"):
            if not (cert_dir / name).is_file() or not (cert_dir / name).resolve().is_relative_to(cert_dir):
                raise ValueError("certificate directory must contain readable fullchain.pem and privkey.pem; external symlinks are not supported")
        tls["certificate_dir"] = str(cert_dir)
    elif "tls" in ingress:
        raise ValueError("tls certificate_dir is only used by bundled HTTPS; external ingress owns its certificates")
    if len(set(ports)) != len(ports):
        raise ValueError("published ingress ports must be distinct")
    resources = value.setdefault("resources", {})
    fields(resources, set(), {"memory_budget_gib", "other_services_memory_gib"})
    resources.setdefault("memory_budget_gib", 6)
    resources.setdefault("other_services_memory_gib", "auto" if rpc["mode"] == "local-node" else 0)
    for key, number in resources.items():
        if key == "other_services_memory_gib" and number == "auto":
            continue
        if type(number) is not int or number < (6 if key == "memory_budget_gib" else 0):
            raise ValueError(f"invalid resource budget: {key}")
    return value, identity


def container_rpc(config):
    """Translate only the colocated node endpoints; host acceptance keeps loopback URLs."""
    rpc = dict(config["rpc"])
    if rpc.get("mode") == "local-node":
        for route in ("read", "trace", "broadcast"):
            rpc[route + "_url"] = "http://rpc-relay:8080/" + route
        if rpc.get("indexer_url"):
            rpc["indexer_url"] = "http://rpc-relay:8080/indexer"
    return rpc


def bitcoin_source(config):
    """Return the single validated Core source, independent of anchor indexing."""
    return next((config[k] for k in ("anchors", "bitcoin") if config.get(k, {}).get("bitcoin_url")), None)


def local_rpc_config(config, *, host):
    """Bridge Docker to host loopback through a private socket, without a host TCP listener."""
    listen = "unix:/run/usdb-rpc/upstream.sock" if host else "8080"
    routes = []
    endpoints = {name: config["rpc"][name + "_url"] for name in ("read", "trace", "broadcast", "indexer")
                 if config["rpc"].get(name + "_url")}
    if bh := config.get("bitcoin_addresses", {}).get("balance_history_url"):
        endpoints["balance-history"] = bh
    if core := bitcoin_source(config):
        endpoints["bitcoin"] = core["bitcoin_url"]
    for route, url in endpoints.items():
        upstream = url if host else "http://unix:/run/usdb-rpc/upstream.sock:/" + route
        parsed = endpoint(upstream) if host else None
        if host and not parsed.path:
            upstream += "/"
        # Use the configured node host, not rpc-relay, to satisfy the node's HTTP vhost policy.
        header = f"proxy_set_header Host {parsed.netloc};" if host else ""
        routes.append(f"    location = /{route} {{\n"
                      f"        if ($request_method != POST) {{ return 405; }}\n"
                      f"        {header}\n        proxy_pass {upstream};\n    }}\n")
    if source := config.get("bitcoin_addresses", {}).get("esplora"):
        # Both hops check the original URI. Never expose a general-purpose relay.
        upstream = source["url"].rstrip("/") + "/" if host else "http://unix:/run/usdb-rpc/upstream.sock:/esplora/"
        authority = endpoint(upstream).netloc if host else "localhost"
        paths = {"transactions": "txs/chain(/[0-9a-f]{64})?", "utxos": "utxo", "mempool": "txs/mempool"}
        allowed = "|".join(path for key, path in paths.items() if source.get(key, True))
        pattern = "^/esplora/(block-height/[0-9]{1,10}|blocks/tip/(height|hash)|address/[a-zA-Z0-9]{14,90}/(" + allowed + "))$"
        routes.append(f"""    location ^~ /esplora/ {{
        if ($request_method != GET) {{ return 405; }}
        if ($request_uri !~ "{pattern}") {{ return 404; }}
        proxy_pass_request_headers off;
        proxy_pass_request_body off;
        proxy_set_header Host {authority};
        proxy_set_header Content-Length "";
        proxy_ignore_headers X-Accel-Redirect;
        proxy_read_timeout 6s;
        proxy_next_upstream off;
        proxy_pass {upstream};
    }}
""")
    health = ("    location = /healthz { return 200 'host relay ready'; }\n" if host else
              "    location = /healthz {\n"
              "        proxy_connect_timeout 1s;\n        proxy_read_timeout 1s;\n"
              "        proxy_pass http://unix:/run/usdb-rpc/upstream.sock:/healthz;\n    }\n")
    return ("worker_processes 1;\npid /tmp/nginx.pid;\nerror_log /dev/stderr warn;\n"
            "events { worker_connections 256; }\nhttp {\n    access_log off;\n    server_tokens off;\n"
            "    client_max_body_size 10m;\n    proxy_connect_timeout 5s;\n    proxy_read_timeout 120s;\n"
            "    proxy_send_timeout 120s;\n    proxy_http_version 1.1;\n    proxy_buffering off;\n"
            f"    server {{\n    listen {listen};\n"
            + health
            + "".join(routes) + "    location / { return 404; }\n    }\n}\n")


def wallet_network(config, identity):
    """Use the advertised origin, independently of where TLS terminates."""
    origin = config["ingress"]["explorer_url"]
    return {"chainId": hex(identity["chain_id"]), "chainName": "USDB Testnet",
            "nativeCurrency": {"name": "USDB", "symbol": "USDB", "decimals": 18},
            "rpcUrls": [origin + "/rpc"], "blockExplorerUrls": [origin],
            "iconUrls": [origin + "/assets/usdb/logo.png"]}


def faucet_token(credentials):
    """Authenticate the ingress's overwritten IP header without storing another operator secret."""
    return hashlib.sha256(b"usdb-faucet-proxy-v1:" + credentials["backend"].encode()).hexdigest()


def client_routes(config, external):
    """Publish a separate static mount without forwarding visitor headers or query strings."""
    ingress = config["ingress"]
    fallback = "    location ^~ /explorer/ { access_log off; return 404; }\n"
    if not ingress.get("client_preview"):
        return "    location = /explorer { access_log off; return 404; }\n" + fallback
    url = endpoint(ingress["explorer_url"], origin=True)
    host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
    port = "" if url.port in (None, 443 if url.scheme == "https" else 80) else f":{url.port}"
    site = f"{url.scheme}://{host}{port}"
    metadata = f'<meta name="usdb-classic" content="{site}">'
    if ingress.get("exposure") == "public" and url.scheme == "https":
        metadata += f'<meta name="usdb-public-base" content="{site}/explorer/">'
    if config.get("faucet", {}).get("enabled"):
        metadata += '<meta name="usdb-faucet" content="enabled">'
    common = """        access_log off;
        if ($request_method !~ ^(GET|HEAD)$) { return 405; }
        proxy_pass_request_headers off;
        proxy_pass_request_body off;
        proxy_set_header Host $host;
        proxy_set_header Content-Length "";
        proxy_set_header Accept-Encoding "";
        proxy_hide_header Set-Cookie;
        add_header X-Content-Type-Options nosniff;
        add_header Referrer-Policy no-referrer;
"""
    if not external:
        common += "        limit_req zone=usdb_client burst=24 nodelay;\n        limit_req_status 429;\n"
    return f"""    location = /explorer {{ access_log off; absolute_redirect off; return 302 /explorer/; }}
    location = /explorer/ {{
{common}        proxy_hide_header Cache-Control;
        proxy_hide_header ETag;
        add_header Cache-Control no-store;
        add_header X-USDB-Explorer preview-v1;
        add_header Content-Security-Policy "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'; form-action 'none'";
        sub_filter '</head>' '{metadata}</head>';
        proxy_pass $usdb_frontend/explorer/index.html;
    }}
    location = /explorer/NOTICE.txt {{
{common}        proxy_pass $usdb_frontend/explorer/NOTICE.txt;
    }}
    location ^~ /explorer/assets/ {{
{common}        if ($uri !~ "^/explorer/assets/[a-zA-Z0-9_.-]+[.](js|css|png|svg)$") {{ return 404; }}
        proxy_pass $usdb_frontend$uri;
    }}
""" + fallback


def nginx_config(config, *, external=False, proxy_token=None):
    """Generate the same protected routing for an existing server or the optional container."""
    ingress = config["ingress"]
    origin = endpoint(ingress["explorer_url"], origin=True)
    host = "127.0.0.1" if ingress["bind_address"] == "0.0.0.0" else ingress["bind_address"]
    web = f"{host}:{ingress['web_port']}" if external else "frontend:3000"
    gateway = f"{host}:{ingress['gateway_port']}" if external else "gateway:8080"
    resolver = "" if external else "    resolver 127.0.0.11 valid=10s ipv6=off;\n"
    routes = resolver + f"""    set $usdb_gateway http://{gateway};
    set $usdb_frontend http://{web};
    client_max_body_size 256k;
    proxy_connect_timeout 5s;
    proxy_read_timeout 20s;
    proxy_send_timeout 20s;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    location = /rpc {{ proxy_pass $usdb_gateway/; }}
    location = /rpc/healthz {{ proxy_pass $usdb_gateway/healthz; }}
    location = /network.json {{ proxy_pass $usdb_gateway/network.json; }}
    location = /api {{ return 404; }}
    location /api/ {{ access_log off; proxy_pass $usdb_gateway$request_uri; }}
    location /socket {{ return 404; }}
    location / {{ proxy_pass $usdb_frontend$request_uri; }}
"""
    routes += client_routes(config, external)
    if config.get("faucet", {}).get("enabled"):
        if not re.fullmatch(r"[0-9a-f]{64}", proxy_token or ""):
            raise ValueError("faucet ingress requires its private proxy token")
        upstream = f"{host}:{ingress['faucet_port']}" if external else "faucet:8080"
        routes += f"""    set $usdb_faucet http://{upstream};
    location ^~ /api/faucet/v1/ {{
        access_log off;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-USDB-Faucet-Proxy {proxy_token};
        proxy_pass $usdb_faucet$request_uri;
    }}
"""
    else:
        routes += '    location ^~ /api/faucet/v1/ { access_log off; default_type application/json; add_header Cache-Control "no-store"; return 200 \'{"enabled":false,"status":"disabled"}\'; }\n'
    if external:
        # Operators include only these locations inside an existing domain's server block.
        return "# Include inside the existing explorer server block; TLS and listeners remain operator-owned.\n" + routes
    http_listen = "    listen 8080;\n"
    if ingress.get("bind_address_ipv6"):
        http_listen += "    listen [::]:8080 ipv6only=on;\n"
    listen = http_listen
    redirect = ""
    if origin.scheme == "https":
        listen = "    listen 8443 ssl;\n    ssl_certificate /tls/fullchain.pem;\n    ssl_certificate_key /tls/privkey.pem;\n    ssl_protocols TLSv1.2 TLSv1.3;\n"
        if ingress.get("bind_address_ipv6"):
            listen += "    listen [::]:8443 ssl ipv6only=on;\n"
        redirect = f"server {{\n{http_listen}    server_name {origin.hostname}; return 308 {ingress['explorer_url']}$request_uri; }}\n"
    limits = "limit_req_zone $binary_remote_addr zone=usdb_client:1m rate=12r/s;\n" if ingress.get("client_preview") else ""
    # Local liveness must not follow a public TLS redirect or depend on the upstream.
    local = 'server { listen 127.0.0.1:8081; location = /healthz { return 200 "ready"; } location / { return 404; } }\n'
    return f"events {{ worker_connections 512; }}\nhttp {{\nserver_tokens off;\naccess_log off;\n{local}{limits}{redirect}server {{\n{listen}    server_name {origin.hostname};\n{routes}}}\n}}\n"


def proxy_port_bindings(ingress, published, target):
    """Publish the bundled proxy on explicit IPv4 and optional IPv6 addresses."""
    ports = [f"{ingress['bind_address']}:{published}:{target}"]
    if ingress.get("bind_address_ipv6"):
        ports.append(f"[{ingress['bind_address_ipv6']}]:{published}:{target}")
    return ports


def service_probes():
    """Local checks only. Canonical data, indexing lag and spendability belong to the collector."""
    def exact(command, expected):
        # Compose unescapes $$ once. Preserve the command exit status even on a partial response.
        return ["CMD-SHELL", f'body=$$({command}) && test "$$body" = {expected}']

    curl = 'curl -q --noproxy "*" --max-time 4 --fail --silent --location --max-redirs 0'
    return {
        "gateway": ["CMD", "/probe", "gateway"],
        "faucet": ["CMD", "/probe", "faucet"],
        "redis": exact("redis-cli -h 127.0.0.1 --raw PING", "PONG"),
        "backend": exact(f"{curl} --max-filesize 1024 http://127.0.0.1:4000/api/health/readiness", "OK"),
        "frontend": ["CMD-SHELL", f'page=$$({curl} --max-filesize 2097152 http://127.0.0.1:3000/) && '
                     'printf "%s" "$$page" | grep -q __NEXT_DATA__'],
        "proxy": exact(f"{curl} --max-filesize 1024 http://127.0.0.1:8081/healthz", "ready"),
    }


def compose_document(config, identity, lock, root):
    """Own only explorer services; upstream nodes are never a Compose dependency."""
    images = {key: value["reference"] for key, value in lock["images"].items()}
    ingress, rpc = config["ingress"], container_rpc(config)
    url = endpoint(ingress["explorer_url"], origin=True)
    # The frontend rejects empty numeric ports; advertise the visitor port, not the local listener.
    visitor_port = str(url.port or (443 if url.scheme == "https" else 80))
    credentials = read_json(root / "credentials.json")
    def service(image, memory, cpus, **options):
        return {"image": image, "platform": "linux/amd64", "restart": "unless-stopped", "mem_limit": memory,
                "cpus": cpus, "security_opt": ["no-new-privileges:true"],
                "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}, **options}
    import hashlib
    database_labels = {"io.usdb.genesis": identity["genesis_block_hash"],
                       "io.usdb.credentials-sha256": hashlib.sha256(credentials["database"].encode()).hexdigest()}
    services = {
        "postgres": service(images["postgres"], "1g", 1, networks=["database"], volumes=["postgres-data:/var/lib/postgresql/data"],
            environment={"POSTGRES_DB": "blockscout", "POSTGRES_USER": "blockscout", "POSTGRES_PASSWORD": credentials["database"]},
            command=["postgres", "-c", "shared_buffers=256MB", "-c", "max_connections=80"],
            healthcheck={"test": ["CMD-SHELL", "pg_isready -U blockscout -d blockscout"], "interval": "5s", "timeout": "3s", "retries": 30}),
        "redis": service(images["redis"], "128m", .25, networks=["database"], command=["redis-server", "--maxmemory", "64mb", "--maxmemory-policy", "allkeys-lru"]),
        "backend": service(images["backend"], "2g", 1.5, networks=["database", "app"],
            command=["sh", "-c", 'bin/blockscout eval "Elixir.Explorer.ReleaseTasks.create_and_migrate()" && bin/blockscout start'],
            volumes=["backend-data:/app/dets"], stop_grace_period="2m", extra_hosts=["host.docker.internal:host-gateway"],
            depends_on={"postgres": {"condition": "service_healthy"}, "redis": {"condition": "service_started"}},
            environment={"DATABASE_URL": f"postgresql://blockscout:{credentials['database']}@postgres:5432/blockscout",
                "ECTO_SSL_MODE": "disable", "ECTO_USE_SSL": "false", "SECRET_KEY_BASE": credentials["backend"],
                "PORT": "4000", "BLOCKSCOUT_HOST": url.netloc, "BLOCKSCOUT_PROTOCOL": url.scheme,
                "ETHEREUM_JSONRPC_VARIANT": "geth", "ETHEREUM_JSONRPC_HTTP_URL": rpc["read_url"],
                "ETHEREUM_JSONRPC_TRACE_URL": rpc["trace_url"], "ETHEREUM_JSONRPC_TRANSPORT": "http",
                # USDB block traces omit txHash, which Blockscout's block parser requires.
                # Trace by the indexed transaction hash to preserve internal calls and their identity.
                "ETHEREUM_JSONRPC_DISABLE_ARCHIVE_BALANCES": "false", "ETHEREUM_JSONRPC_GETH_TRACE_BY_BLOCK": "false",
                "INDEXER_INTERNAL_TRANSACTIONS_TRACER_TYPE": "call_tracer",
                "ETHEREUM_JSONRPC_DEBUG_TRACE_TRANSACTION_TIMEOUT": "5s", "ETHEREUM_JSONRPC_HTTP_TIMEOUT": "10000",
                "CHAIN_ID": str(identity["chain_id"]), "COIN": "USDB", "COIN_NAME": "USDB Testnet", "CHAIN_TYPE": "default",
                "DISABLE_MARKET": "true", "DISABLE_FILE_LOGGING": "true", "DISABLE_WEBAPP": "true",
                "API_V2_ENABLED": "true", "API_V1_READ_METHODS_DISABLED": "true", "API_V1_WRITE_METHODS_DISABLED": "true",
                "API_GRAPHQL_ENABLED": "false", "ACCOUNT_ENABLED": "false", "ADMIN_PANEL_ENABLED": "false",
                "POOL_SIZE": "10", "POOL_SIZE_API": "5", "ERL_FLAGS": "+S 2:2",
                "INDEXER_CATCHUP_BLOCKS_BATCH_SIZE": "10", "INDEXER_CATCHUP_BLOCKS_CONCURRENCY": "1",
                "INDEXER_INTERNAL_TRANSACTIONS_CONCURRENCY": "1", "INDEXER_COIN_BALANCES_CONCURRENCY": "1",
                "INDEXER_RECEIPTS_CONCURRENCY": "1", "INDEXER_DISABLE_BLOCK_REWARD_FETCHER": "true",
                "INDEXER_DISABLE_PENDING_TRANSACTIONS_FETCHER": "true", "INDEXER_DISABLE_BEACON_BLOB_FETCHER": "true",
                "INDEXER_DISABLE_WITHDRAWALS_FETCHER": "true", "REDIS_URL": "redis://redis:6379"}),
        "frontend": service(images["frontend"], "1g", .75, networks=["app"],
            environment={"HOSTNAME": "0.0.0.0", "NEXT_PUBLIC_NETWORK_NAME": "USDB Testnet", "NEXT_PUBLIC_NETWORK_SHORT_NAME": "USDB",
                "NEXT_PUBLIC_NETWORK_ID": str(identity["chain_id"]), "NEXT_PUBLIC_NETWORK_CURRENCY_NAME": "USDB",
                "NEXT_PUBLIC_NETWORK_CURRENCY_SYMBOL": "USDB", "NEXT_PUBLIC_NETWORK_CURRENCY_DECIMALS": "18",
                "NEXT_PUBLIC_NETWORK_RPC_URL": ingress["explorer_url"] + "/rpc", "NEXT_PUBLIC_IS_TESTNET": "true",
                "NEXT_PUBLIC_API_HOST": url.hostname, "NEXT_PUBLIC_API_PORT": visitor_port, "NEXT_PUBLIC_API_PROTOCOL": url.scheme,
                "NEXT_PUBLIC_APP_HOST": url.hostname, "NEXT_PUBLIC_APP_PORT": visitor_port, "NEXT_PUBLIC_APP_PROTOCOL": url.scheme,
                "NEXT_PUBLIC_API_BASE_PATH": "/", "NEXT_PUBLIC_HOMEPAGE_CHARTS": "[]", "NEXT_PUBLIC_HOMEPAGE_STATS": "[]",
                "NEXT_PUBLIC_VIEWS_BLOCK_HIDDEN_FIELDS": '["burnt_fees","total_reward"]',
                "NEXT_PUBLIC_VIEWS_TX_HIDDEN_FIELDS": '["burnt_fees","gas_fees"]',
                "NEXT_PUBLIC_MAINTENANCE_ALERT_MESSAGE": "USDB 预览：区块奖励与分账请在 USDB → Block economics 中逐块核验；全网供应量统计尚未验收，实时推送暂未开放。",
                "NEXT_PUBLIC_NETWORK_VERIFICATION_TYPE": "mining"}),
        "gateway": service(images.get("gateway", config["deployment_id"] + "-gateway:local"), "256m", .25, networks=["app"],
            environment={"RPC_UPSTREAM": rpc["read_url"], "BROADCAST_UPSTREAM": rpc["broadcast_url"],
                         "CHAIN_ID_HEX": hex(identity["chain_id"]), "GENESIS_HASH": identity["genesis_block_hash"],
                         "INDEXER_UPSTREAM": rpc.get("indexer_url") or "",
                         "SOURCEDAO_URL": config.get("sourcedao_url", ""),
                         "NETWORK_IDENTITY_JSON": json.dumps({key: identity[key] for key in (
                             "bundle_id", "chain_id", "genesis_block_hash", "btc_network_id", "btc_rules_scope", "btc_index_origin_height", "btc_activation_registry_id")}),
                         "NETWORK_FILE": "/config/network.json"},
            extra_hosts=["host.docker.internal:host-gateway"], volumes=[f"{root}/network.json:/config/network.json:ro"],
            read_only=True, cap_drop=["ALL"]),
    }
    if "gateway" not in images:
        services["gateway"]["build"] = {"context": str(root / "build"), "dockerfile": "Dockerfile.gateway", "args": {"GO_IMAGE": images["go"]}}
    if lock["images"]["frontend"].get("build_from_source"):
        services["frontend"]["image"] = config["deployment_id"] + "-frontend:local"
        services["frontend"]["build"] = {"context": str(root / "build"), "dockerfile": "frontend/Dockerfile",
                                           "args": {"NODE_IMAGE": images["node"]}}
    binding = ingress["bind_address"]
    if ingress["mode"] == "external":
        services["frontend"]["ports"] = [f"{binding}:{ingress['web_port']}:3000"]
        services["gateway"]["ports"] = [f"{binding}:{ingress['gateway_port']}:8080"]
    else:
        ports = proxy_port_bindings(ingress, ingress['http_port'], 8080)
        volumes = [f"{root}/nginx.conf:/etc/nginx/nginx.conf:ro"]
        if url.scheme == "https":
            ports.extend(proxy_port_bindings(ingress, ingress['https_port'], 8443))
            volumes.append(f"{ingress['tls']['certificate_dir']}:/tls:ro")
        services["proxy"] = service(images["nginx"], "128m", .25, networks=["app"], ports=ports, volumes=volumes,
            depends_on={name: {"condition": "service_started"} for name in ("frontend", "gateway")})
    document = {"name": config["deployment_id"], "services": services,
            "networks": {"database": {"internal": True}, "app": {}},
            "volumes": {"postgres-data": {"labels": database_labels}, "backend-data": {}}}
    if config.get("trends", {}).get("enabled"):
        services["gateway"]["environment"]["USDB_TRENDS"] = "1"
    anchors = config.get("anchors", {})
    if anchors.get("enabled"):
        gateway = services["gateway"]
        document["volumes"]["anchor-data"] = {"labels": {"io.usdb.genesis": identity["genesis_block_hash"]}}
        gateway["environment"]["ANCHOR_DB"] = "/data/anchors.sqlite"
        gateway["volumes"].append("anchor-data:/data")
    if core := bitcoin_source(config):
        gateway = services["gateway"]
        gateway["environment"]["BITCOIN_UPSTREAM"] = (
            "http://rpc-relay:8080/bitcoin" if rpc["mode"] == "local-node" else core["bitcoin_url"])
        gateway["volumes"].append(f"{core['auth_file']}:/config/bitcoin.auth:ro")
    addresses = config.get("bitcoin_addresses", {})
    if source := addresses.get("esplora"):
        services["gateway"]["environment"].update(
            ESPLORA_UPSTREAM="http://rpc-relay:8080/esplora" if rpc["mode"] == "local-node" else source["url"],
            ESPLORA_FEATURES=",".join(key for key in ESPLORA_FEATURES if source.get(key, True)))
    if addresses.get("miner_passes"):
        services["gateway"]["environment"]["BITCOIN_MINER_PASSES"] = "1"
    if bh := addresses.get("balance_history_url"):
        services["gateway"]["environment"]["BALANCE_HISTORY_UPSTREAM"] = (
            "http://rpc-relay:8080/balance-history" if rpc["mode"] == "local-node" else bh)
    if config.get("bitcoin", {}).get("enabled"):
        services["gateway"]["environment"]["BITCOIN_BROWSE"] = "1"
    if ingress.get("bind_address_ipv6"):
        # Native IPv6 avoids an IPv6-to-IPv4 userland proxy obscuring visitor IPs.
        # Internal database, node relay and faucet networks remain private IPv4.
        document["networks"]["app"]["enable_ipv6"] = True
    if config.get("faucet", {}).get("enabled"):
        policy = {key: value for key, value in config["faucet"].items() if key != "enabled"}
        policy.update(chain_id=str(identity["chain_id"]), genesis_hash=identity["genesis_block_hash"],
                      read_url=rpc["read_url"], broadcast_url=rpc["broadcast_url"],
                      origin=ingress["explorer_url"], proxy_token=faucet_token(credentials))
        document["networks"]["faucet"] = {"internal": True}
        document["volumes"]["faucet-data"] = {"labels": {"io.usdb.genesis": identity["genesis_block_hash"]}}
        services["faucet"] = service(services["gateway"]["image"], "256m", .5,
            entrypoint=["/faucet"], command=["serve"], networks=["faucet"],
            environment={"FAUCET_CONFIG": json.dumps(policy)},
            volumes=["faucet-data:/data"], read_only=True, cap_drop=["ALL"],
            tmpfs=["/tmp:size=16m,mode=1777"], extra_hosts=["host.docker.internal:host-gateway"],
            stop_grace_period="30s")
        if "build" in services["gateway"]:
            services["faucet"]["build"] = dict(services["gateway"]["build"])
        # Docker host port publishing requires a non-internal network, including
        # when an external ingress fronts a colocated node's private RPC relay.
        if rpc["mode"] != "local-node" or ingress["mode"] == "external":
            document["networks"]["faucet-outbound"] = {}
            services["faucet"]["networks"].append("faucet-outbound")
        if ingress["mode"] == "external":
            services["faucet"]["ports"] = [f"{binding}:{ingress['faucet_port']}:8080"]
        else:
            services["proxy"]["networks"].append("faucet")
            services["proxy"]["depends_on"]["faucet"] = {"condition": "service_started"}
    if rpc.get("mode") == "local-node":
        document["networks"]["rpc"] = {"internal": True}
        document["volumes"]["rpc-socket"] = {}
        for name in ("rpc-host", "rpc-relay"):
            services[name] = service(images["nginx"], "64m", .25,
                entrypoint=["nginx", "-g", "daemon off;"], read_only=True,
                cap_drop=["NET_RAW", "NET_BIND_SERVICE"],
                tmpfs=["/tmp:size=16m", "/var/cache/nginx:size=16m"],
                volumes=[f"{root}/{name}.conf:/etc/nginx/nginx.conf:ro",
                         "rpc-socket:/run/usdb-rpc" + (":ro" if name == "rpc-relay" else "")])
        services["rpc-host"]["network_mode"] = "host"
        services["rpc-host"]["entrypoint"] = ["sh", "/etc/usdb-rpc/start-host.sh"]
        services["rpc-host"]["volumes"].append(f"{root}/start-rpc-host.sh:/etc/usdb-rpc/start-host.sh:ro")
        # Probe the listener itself: a stale pathname survives crashes and must not pass readiness.
        services["rpc-host"]["healthcheck"] = {
            "test": ["CMD", "curl", "--noproxy", "*", "--fail", "--silent", "--show-error", "--max-time", "1",
                     "--unix-socket", "/run/usdb-rpc/upstream.sock", "http://localhost/healthz"],
            "interval": "2s", "timeout": "2s", "retries": 15}
        services["rpc-relay"].update(networks=["rpc"], depends_on={"rpc-host": {"condition": "service_healthy"}},
            healthcheck={"test": ["CMD", "wget", "-q", "-O", "/dev/null", "-T", "1", "http://127.0.0.1:8080/healthz"],
                         "interval": "2s", "timeout": "2s", "retries": 15})
        for name in ("backend", "gateway", *(("faucet",) if "faucet" in services else ())):
            services[name]["networks"].append("rpc")
            services[name].pop("extra_hosts")
            services[name].setdefault("depends_on", {})["rpc-relay"] = {"condition": "service_healthy"}
    for name, test in service_probes().items():
        if name in services:
            services[name]["healthcheck"] = dict(test=test, interval="30s", timeout="6s", retries=3,
                                                  start_period="120s" if name == "backend" else "30s")
    return document
