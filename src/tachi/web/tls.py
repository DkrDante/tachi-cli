"""HTTPS for the phone app, so it can work offline.

iPhones only allow offline storage (service workers) on secure pages. tachi makes
its own small certificate authority once, and a server certificate for the
computer's current addresses signed by it. You install the authority's
certificate on the phone one time; after that https://<computer>:<port> is trusted,
and the server certificate is re-issued by itself whenever the address changes.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import ssl
from pathlib import Path

from ..config import config_dir

CA_NAME = "tachi local CA"
# The authority may only vouch for home-network names and addresses (name constraints), so even if its
# private key leaked it couldn't be used to impersonate a real website on a phone that trusts it.
PERMITTED_DNS = ["local", "localhost", "ts.net"]  # *.local (Bonjour), Tailscale MagicDNS
PERMITTED_NETS = ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
                  "::1/128", "fd00::/8", "fe80::/10"]


def _dir() -> Path:
    d = config_dir() / "tls"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ca_cert_path() -> Path:
    return _dir() / "ca.crt"


def _write_private(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    path.chmod(0o600)


def _ensure_ca():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key_path, crt_path = _dir() / "ca.key", ca_cert_path()
    if key_path.exists() and crt_path.exists():
        key = serialization.load_pem_private_key(key_path.read_bytes(), None)
        cert = x509.load_pem_x509_certificate(crt_path.read_bytes())
        try:
            cert.extensions.get_extension_for_class(x509.NameConstraints)
            return key, cert
        except x509.ExtensionNotFound:  # made by an older tachi without the limits: replace it
            (_dir() / "server.json").unlink(missing_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CA_NAME),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "tachi")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                         content_commitment=False, key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.NameConstraints(
                permitted_subtrees=[x509.DNSName(d) for d in PERMITTED_DNS]
                + [x509.IPAddress(ipaddress.ip_network(n)) for n in PERMITTED_NETS],
                excluded_subtrees=None), critical=True)
            .sign(key, hashes.SHA256()))
    _write_private(key_path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    crt_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key, cert


def _server_cert(hosts: list[str]) -> tuple[Path, Path]:
    """A cert for these hosts, re-issued when the host list changes (new Wi-Fi address)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    d = _dir()
    crt, key_path, meta = d / "server.crt", d / "server.key", d / "server.json"
    hosts = sorted(set(hosts) | {"localhost", "127.0.0.1"})
    info = json.loads(meta.read_text()) if meta.exists() else {}
    now = dt.datetime.now(dt.timezone.utc)
    fresh = info.get("hosts") == hosts and info.get("expires", 0) > now.timestamp() + 30 * 86400
    if fresh and crt.exists() and key_path.exists():
        return crt, key_path
    ca_key, ca_cert = _ensure_ca()
    key = ec.generate_private_key(ec.SECP256R1())
    sans = []
    for h in hosts:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            sans.append(x509.DNSName(h))
    expires = now + dt.timedelta(days=800)  # iOS refuses server certs valid for more than 825 days
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])]))
            .issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(expires)
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_private(key_path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(serialization.Encoding.PEM))
    meta.write_text(json.dumps({"hosts": hosts, "expires": expires.timestamp()}))
    return crt, key_path


def context(hosts: list[str]) -> ssl.SSLContext:
    crt, key = _server_cert(hosts)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    return ctx
