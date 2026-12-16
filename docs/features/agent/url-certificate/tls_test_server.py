"""Serve a generated certificate over TLS on 127.0.0.1, for the url-certificate test runs.

    python3 docs/features/agent/url-certificate/tls_test_server.py {expired|weak} [PORT]

expired: a self-signed EC certificate for localhost / 127.0.0.1 that expired 30 days ago.
weak:    a self-signed, still valid RSA-1024 certificate for localhost / 127.0.0.1, signed
         with SHA-256 (cryptography refuses to sign with SHA-1, so no SHA-1 case can be made).

PORT defaults to 8444. The server answers handshakes until stopped with Ctrl+C. It sends no
HTTP, which url_certificate.py doesn't need. Needs the cryptography package.
"""

import ipaddress
import os
import socket
import ssl
import sys
import tempfile
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID


def make_certificate(kind):
    now = datetime.now(timezone.utc)
    if kind == "expired":
        key = ec.generate_private_key(ec.SECP256R1())
        before, after = now - timedelta(days=120), now - timedelta(days=30)
    elif kind == "weak":
        key = rsa.generate_private_key(65537, 1024)
        before, after = now - timedelta(days=1), now + timedelta(days=90)
    else:
        sys.exit(f"unknown kind {kind!r}: use expired or weak")
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    san = x509.SubjectAlternativeName(
        [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(before)
        .not_valid_after(after)
        .add_extension(san, critical=False)
        .sign(key, hashes.SHA256())
    )
    return cert, key


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    kind = sys.argv[1]
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8444
    cert, key = make_certificate(kind)

    folder = tempfile.mkdtemp()
    cert_path, key_path = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ))

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    if kind == "weak":
        context.set_ciphers("DEFAULT:@SECLEVEL=0")  # let OpenSSL serve a 1024-bit key
    context.load_cert_chain(cert_path, key_path)

    with socket.create_server(("127.0.0.1", port)) as listener:
        print(f"serving the {kind} certificate on https://127.0.0.1:{port}/ (Ctrl+C to stop)", flush=True)
        while True:
            conn, _ = listener.accept()
            conn.settimeout(5)
            try:
                with context.wrap_socket(conn, server_side=True) as tls:
                    tls.recv(1)  # hold the connection until the client closes it
            except (OSError, ssl.SSLError):
                pass


if __name__ == "__main__":
    main()
