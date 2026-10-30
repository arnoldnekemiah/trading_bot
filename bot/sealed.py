"""Client MT5 passwords sealed to the trading node's key (FR-29).

The API seals each password with the node's PUBLIC key (`NODE_PUBLIC_KEY` in .env) and stores only the result in
`account_secrets`. Only the node agent, which holds the private key in a root-only file, can unseal it to log the
account's terminal in. A database dump, a backup copy or a compromised API/dashboard reveals no MT5 password.

    .venv/bin/python scripts/node_keys.py      # makes the key pair: prints NODE_PUBLIC_KEY, writes the private key
"""

from __future__ import annotations

import base64
import binascii
import hashlib

from nacl.public import PrivateKey, PublicKey, SealedBox


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _raw(key: str) -> bytes:
    return base64.b64decode(key.strip(), validate=True)


def new_keypair() -> tuple[str, str]:
    """(public key, private key), both base64."""
    sk = PrivateKey.generate()
    return _b64(bytes(sk.public_key)), _b64(bytes(sk))


def valid_public_key(public_key: str | None) -> bool:
    try:
        return bool(public_key) and len(_raw(public_key)) == PublicKey.SIZE
    except (binascii.Error, ValueError):
        return False


def key_id(public_key: str) -> str:
    """Short fingerprint of a public key: which node key sealed a secret."""
    return hashlib.sha256(_raw(public_key)).hexdigest()[:12]


def seal(plaintext: str, public_key: str) -> str:
    return _b64(SealedBox(PublicKey(_raw(public_key))).encrypt(plaintext.encode()))


def unseal(sealed: str, private_key: str) -> str:
    return SealedBox(PrivateKey(_raw(private_key))).decrypt(base64.b64decode(sealed)).decode()
