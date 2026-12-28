"""The public randomness beacon mixed into battle seeds: drand quicknet (League of Entropy).

The daily secret alone lets the server know every roll in advance. Each tick therefore also mixes in
the first drand round published after the tick has loaded its orders, which nobody (the server
included) can know beforehand. A battle's rolls need both: the secret (revealed the next day) and
the round (public a few seconds after the tick).

Pure: round arithmetic, the randomness check, and the quicknet signature check.
`atlas_realms.tick.beacon` does the fetching. A round is kept only when its signature verifies
under `PUBLIC_KEY` for `SCHEME`; the hash check alone is not that, since the relay chooses both.
"""

import hashlib
import math
from dataclasses import dataclass

CHAIN_HASH = "52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971"
PUBLIC_KEY = (
    "83cf0f2896adee7eb8b5f01fcad3912212c437e0073e911fb90022d3e760183c8c4b450b6a0a6c3ac6a5776a2d1064510d1fec758c921cc22b0e1"
    "7e63aaf4bcb5ed66304de9cf809bd274ca73bab4af5a6e9c76a4bc09e76eae8991ef5ece45a"
)
SCHEME = "bls-unchained-g1-rfc9380"
GENESIS = 1692803367  # unix seconds of round 1
PERIOD = 3  # seconds between rounds


@dataclass(frozen=True, slots=True)
class Beacon:
    round: int
    signature: bytes

    @property
    def randomness(self) -> bytes:
        """drand's randomness is sha256 of the round's signature."""
        return hashlib.sha256(self.signature).digest()


def round_time(r: int) -> int:
    """Unix seconds at which round `r` is published."""
    return GENESIS + (r - 1) * PERIOD


def round_at(ts: float) -> int:
    """The latest round published at or before `ts` (0 before genesis)."""
    return 0 if ts < GENESIS else math.floor((ts - GENESIS) / PERIOD) + 1


def round_after(ts: float) -> int:
    """The first round published strictly after `ts`: the one a tick that loaded its orders at `ts` uses."""
    return round_at(ts) + 1


def matches(b: Beacon, randomness_hex: str) -> bool:
    """A relay's reply is consistent: its randomness is the hash of its signature."""
    return b.randomness.hex() == randomness_hex.lower()


# quicknet hashes the signature's message to G1 with this RFC 9380 tag (basic BLS, not proof-of-possession).
_DST = b"BLS_SIG_BLS12381G1_XMD:SHA-256_SSWU_RO_NUL_"
_group_key = None


def verified(b: Beacon) -> bool:
    """Whether `b.signature` is the quicknet group's BLS signature of round `b.round`.

    `SCHEME` signs sha256 of the round as eight big-endian bytes. The signature is a compressed
    G1 point and `PUBLIC_KEY` a compressed G2 point, in the Zcash encoding py_ecc decompresses.
    """
    if SCHEME != "bls-unchained-g1-rfc9380" or not 1 <= b.round < 2**64 or len(b.signature) != 48:
        return False
    try:
        return _quicknet_signature(b.round, b.signature)
    except (TypeError, ValueError):
        return False


def _quicknet_signature(round_: int, signature: bytes) -> bool:
    global _group_key
    from py_ecc.bls.hash_to_curve import hash_to_G1
    from py_ecc.bls.point_compression import decompress_G1, decompress_G2
    from py_ecc.optimized_bls12_381 import G2, Z1, Z2, curve_order, multiply, pairing

    if _group_key is None:
        raw = bytes.fromhex(PUBLIC_KEY)
        pk = decompress_G2((int.from_bytes(raw[:48], "big"), int.from_bytes(raw[48:], "big")))
        if pk == Z2 or multiply(pk, curve_order) != Z2:
            raise ValueError("public key is not in the subgroup")
        _group_key = pk
    sig = decompress_G1(int.from_bytes(signature, "big"))
    if sig == Z1 or multiply(sig, curve_order) != Z1:
        return False
    message = hashlib.sha256(round_.to_bytes(8, "big")).digest()
    hashed = hash_to_G1(message, _DST, hashlib.sha256)
    # e(pk, H(round)) == e(g2, signature). py_ecc's pairing takes the G2 point first.
    return pairing(_group_key, hashed) == pairing(G2, sig)
