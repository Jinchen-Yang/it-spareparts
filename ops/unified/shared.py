"""Development-only paired credentials, TLS trust and read-only checks."""

from hashlib import sha256
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile


TLS = "https://shared-api:8443"
API = TLS + "/api/integrations/"
DATA = Path(__file__).resolve().parent / "shared/data"
# The price API uses the same CatalogKey dependency as the directory.
FROM_ITSP = {
    "SHOP_GALLERY_TOKEN": "GALLERY_INTEGRATION_TOKEN_SHA256",
    "MODEL_PARTS_SHOP_STOCK_TOKEN": "MODEL_PARTS_STOCK_TOKEN_SHA256",
    "SHOP_CATALOG_SYNC_TOKEN": "CATALOG_SYNC_TOKEN_SHA256",
    "SHOP_CYCLE_SELL_TOKEN": "CYCLE_SELL_TOKEN_SHA256",
}
FROM_SHOP = {
    "ITSP_CATALOG_TOKEN": "RESALE_CATALOG_TOKEN_SHA256",
    "ITSP_PN_MASTER_TOKEN": "PN_MASTER_INTEGRATION_TOKEN_SHA256",
    "MODEL_PARTS_ITSP_CATALOG_TOKEN": "MODEL_PARTS_CATALOG_TOKEN_SHA256",
    "SHARED_RECEIPTS_TOKEN": "RESALE_EXPORT_TOKEN_SHA256",
}


def environment(tokens):
    main = {
        "SHOP_GALLERY_BASE_URL": TLS,
        "MODEL_PARTS_SHOP_STOCK_URL": API + "model-parts/v1/stock",
        "SHOP_CATALOG_SYNC_URL": API + "catalog/parts/sync",
        "SHOP_CYCLE_SELL_URL": API + "cycle/sell-intents",
    }
    shop = {
        "ITSP_BASE_URL": TLS,
        "ITSP_CATALOG_URL": API + "resale/parts",
        "PRICE_REFERENCE_URL": API + "resale/parts/price-reference",
        "PRICE_REFERENCE_TOKEN": tokens["ITSP_CATALOG_TOKEN"],
        "MODEL_PARTS_ITSP_CATALOG_URL": API + "model-parts/v3/catalog",
    }
    for sender, receiver, mapping in ((main, shop, FROM_ITSP), (shop, main, FROM_SHOP)):
        for name, digest in mapping.items():
            sender[name] = tokens[name]
            receiver[digest] = sha256(tokens[name].encode("ascii")).hexdigest()
    return {"itsp.env": main, "shop.env": shop}


def openssl(directory, *args):
    result = subprocess.run(["openssl", *args], cwd=directory, capture_output=True, timeout=45)
    if result.returncode:
        raise SystemExit(f"OpenSSL {args[0]} failed. Check the local test certificate.")
    return result.stdout


def initialize():
    os.umask(0o077)
    DATA.parent.mkdir(exist_ok=True)
    names = FROM_ITSP | FROM_SHOP
    if not DATA.exists():
        with tempfile.TemporaryDirectory(dir=DATA.parent) as tmp:
            base = Path(tmp)
            tokens = {key: secrets.token_hex(32) for key in names}
            for filename, values in environment(tokens).items():
                (base / filename).write_text("".join(f"{k}={v}\n" for k, v in values.items()),
                                             encoding="ascii", newline="\n")
            openssl(base, "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-days", "366", "-sha256", "-subj", "/CN=ITSP private development CA",
                    "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                    "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                    "-keyout", "ca.key", "-out", "ca.pem")
            openssl(base, "req", "-new", "-newkey", "rsa:2048", "-nodes",
                    "-subj", "/CN=shared-api", "-keyout", "server.key", "-out", "server.csr")
            (base / "tls.ext").write_text(
                "subjectAltName=DNS:shared-api\nbasicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n",
                encoding="ascii")
            openssl(base, "x509", "-req", "-in", "server.csr", "-CA", "ca.pem",
                    "-CAkey", "ca.key", "-set_serial", "0x" + secrets.token_hex(16),
                    "-out", "server.pem", "-days", "365", "-sha256", "-extfile", "tls.ext")
            for path in ("ca.key", "server.csr", "tls.ext"):
                (base / path).unlink()
            (base / "ca.pem").chmod(0o644)
            base.rename(DATA)
    files = ("itsp.env", "shop.env", "server.key", "ca.pem", "server.pem")
    if DATA.is_symlink() or any((DATA / f).is_symlink() or not (DATA / f).is_file() for f in files):
        raise SystemExit("Incomplete or invalid private development configuration")
    openssl(DATA, "verify", "-CAfile", "ca.pem", "-verify_hostname", "shared-api", "server.pem")
    if openssl(DATA, "pkey", "-in", "server.key", "-pubout") != openssl(
            DATA, "x509", "-in", "server.pem", "-pubkey", "-noout"):
        raise SystemExit("Development server certificate and key do not match")
    contents = {name: (DATA / name).read_text(encoding="ascii") for name in files[:2]}
    pairs = dict(line.partition("=")[::2] for text in contents.values() for line in text.splitlines())
    values = {key: pairs.get(key, "") for key in names}
    if len(set(values.values())) != len(values) or any(
            not re.fullmatch("[0-9a-f]{64}", token) for token in values.values()):
        raise SystemExit("Missing or duplicate integration credentials")
    for filename, expected in environment(values).items():
        if contents[filename] != "".join(f"{k}={v}\n" for k, v in expected.items()):
            raise SystemExit(f"Unexpected shared configuration in {filename}")
    print("Development TLS certificate and integration credentials verified.")


def configure(env):
    # Cycle delivery also treats provision of its receiving credential as opt-in.
    for flag, keys in (
        ("SHARED_CYCLE", ("SHOP_CYCLE_SELL_ENABLED",)),
        ("SHARED_NOTIFY", ("SHOP_CATALOG_SYNC_ENABLED", "CATALOG_SYNC_ENABLED")),
    ):
        switch = env.get(flag, "")
        if switch not in ("", "true", "false"):
            raise SystemExit(f"Invalid {flag}")
        if switch:
            for key in keys:
                env[key] = switch
    if env.get("SHARED_CYCLE") != "true":
        if env.get("SHOP_CYCLE_SELL_ENABLED", "").lower() in ("true", "1", "yes", "on"):
            raise SystemExit("Set SHARED_CYCLE=true to configure both sides of cycle delivery")
        env.pop("CYCLE_SELL_TOKEN_SHA256", None)


def entry(command):
    # Both Dockerfiles place certifi in the service user's writable image layer.
    # httpx with trust_env=False deliberately ignores SSL_CERT_FILE.
    import certifi

    if os.environ.get("UNIFIED_MODE") != "true" or not command:
        raise SystemExit("Only the unified development stack can use this entrypoint")
    configure(os.environ)
    bundle = Path(certifi.where())
    ca = Path("/etc/itsp-dev-ca.pem").read_bytes().strip()
    if ca not in bundle.read_bytes():
        with bundle.open("ab") as output:
            output.write(b"\n" + ca + b"\n")
    os.environ["SSL_CERT_FILE"] = str(bundle)
    os.execvp(command[0], command)


def smoke():
    import httpx

    env = os.environ
    role = "itsp" if "SHOP_GALLERY_TOKEN" in env else "shop"
    with httpx.Client(trust_env=False, timeout=20, follow_redirects=False) as client:
        def check(key, url, payload=None):
            headers = {"X-Actor-System": role, "X-Actor-User": "dev-probe",
                       "Accept-Encoding": "identity"}
            for signed in (False, True):
                if signed:
                    headers["Authorization"] = "Bearer " + env[key]
                response = client.request("POST" if payload else "GET", url, json=payload,
                                          headers=headers)
                if response.status_code != (200 if signed else 401):
                    raise SystemExit(f"Unexpected status {response.status_code} for {url}")
                if signed and not isinstance(response.json(), dict):
                    raise SystemExit(f"Expected a JSON object for {url}")
            print("OK", url)
        if role == "itsp":
            check("MODEL_PARTS_SHOP_STOCK_TOKEN", env["MODEL_PARTS_SHOP_STOCK_URL"],
                  {"partIds": ["1"]})
            check("SHOP_GALLERY_TOKEN", API + "gallery/model-parts/images?partIds=1")
        else:
            check("ITSP_CATALOG_TOKEN", env["ITSP_CATALOG_URL"] + "/list", {"limit": 1})
            check("PRICE_REFERENCE_TOKEN", env["PRICE_REFERENCE_URL"] + "?pn=dev-probe")
            check("ITSP_PN_MASTER_TOKEN", API + "pn-master/changes?limit=1")
            check("SHARED_RECEIPTS_TOKEN", API + "resale/bad-receipts?contract=2&limit=1")
            for version in (1, 2, 3):
                check("MODEL_PARTS_ITSP_CATALOG_TOKEN", API + f"model-parts/v{version}/catalog")


if __name__ == "__main__":
    if sys.argv[1:] == ["init"]:
        initialize()
    elif sys.argv[1:] == ["smoke"]:
        smoke()
    elif sys.argv[1:2] == ["entry"]:
        entry(sys.argv[2:])
    else:
        raise SystemExit("Expected init, entry or smoke")
