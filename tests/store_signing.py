"""Test-only signers that stand in for Apple and Google, so the real store clients are tested offline.

- `AppleTestChain`: a root, an intermediate and a leaf certificate shaped like Apple's (the two Apple OIDs
  the library checks), and ES256 JWS with the chain in `x5c`, as the App Store signs its data.
- `google_oidc_token`: an RS256 token like the one Pub/Sub puts on a push.
"""

import base64
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

APPLE_LEAF_OID = "1.2.840.113635.100.6.11.1"
APPLE_INTERMEDIATE_OID = "1.2.840.113635.100.6.2.1"


def certificate(
    name: str,
    key: ec.EllipticCurvePrivateKey,
    issuer_name: str,
    issuer_key: ec.EllipticCurvePrivateKey,
    *,
    ca: bool,
    apple_oid: str | None = None,
) -> x509.Certificate:
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_name)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=not ca,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=ca,
                crl_sign=ca,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False
        )
    )
    if apple_oid:
        builder = builder.add_extension(
            x509.UnrecognizedExtension(x509.ObjectIdentifier(apple_oid), b"\x05\x00"), critical=False
        )
    return builder.sign(issuer_key, hashes.SHA256())


def der_b64(cert: x509.Certificate) -> str:
    return base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()


class AppleTestChain:
    def __init__(self) -> None:
        root_key = ec.generate_private_key(ec.SECP256R1())
        intermediate_key = ec.generate_private_key(ec.SECP256R1())
        self.leaf_key = ec.generate_private_key(ec.SECP256R1())
        self.root = certificate("Test Root", root_key, "Test Root", root_key, ca=True)
        self.intermediate = certificate(
            "Test Intermediate",
            intermediate_key,
            "Test Root",
            root_key,
            ca=True,
            apple_oid=APPLE_INTERMEDIATE_OID,
        )
        self.leaf = certificate(
            "Test Leaf",
            self.leaf_key,
            "Test Intermediate",
            intermediate_key,
            ca=False,
            apple_oid=APPLE_LEAF_OID,
        )

    @property
    def root_der(self) -> bytes:
        return self.root.public_bytes(serialization.Encoding.DER)

    def sign(self, payload: dict[str, Any], key: ec.EllipticCurvePrivateKey | None = None) -> str:
        """A JWS as the App Store makes it; `key` signs with another key (a forgery) over the same chain."""
        x5c = [der_b64(self.leaf), der_b64(self.intermediate), der_b64(self.root)]
        claims = {"signedDate": int(time.time() * 1000)} | payload
        return jwt.encode(claims, key or self.leaf_key, algorithm="ES256", headers={"x5c": x5c})


def google_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def google_oidc_token(key: rsa.RSAPrivateKey, **claims: Any) -> str:
    now = int(time.time())
    body = {
        "iss": "https://accounts.google.com",
        "aud": "https://api.example.com/api/v1/webhooks/google-play",
        "email": "pubsub-push@example.iam.gserviceaccount.com",
        "email_verified": True,
        "iat": now,
        "exp": now + 3600,
        "sub": "1234567890",
    } | claims
    return jwt.encode(body, key, algorithm="RS256", headers={"kid": "test-key"})
