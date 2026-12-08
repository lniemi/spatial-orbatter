"""ORBAT Mapper's encrypted scenario files (utils/crypto.ts): the scenario's JSON encrypted
with AES-256-GCM under a key PBKDF2-SHA-256 derives from a password, the file's version and
header bound to it as additional data. QGIS's Python has no AES, so AES and GCM are written
out here (FIPS 197, SP 800-38D); PBKDF2 is hashlib's. Pure Python.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os

ENCRYPTED_TYPE = "ORBAT-mapper-encrypted"
ENCRYPTION_VERSION = "1.0.0"
DEFAULT_ITERATIONS = 600_000
SALT_LENGTH = 16
IV_LENGTH = 12


class DecryptionError(ValueError):
    """The password is wrong, or the file or its header has been changed."""


# -- AES (FIPS 197) ------------------------------------------------------------------------


def _sbox() -> list[int]:
    box = [0] * 256
    p = q = 1
    while True:
        # p runs through the field's elements, q through their inverses.
        p ^= ((p << 1) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        rotated = q ^ ((q << 1 | q >> 7) & 0xFF) ^ ((q << 2 | q >> 6) & 0xFF) ^ ((q << 3 | q >> 5) & 0xFF)
        rotated ^= (q << 4 | q >> 4) & 0xFF
        box[p] = rotated ^ 0x63
        if p == 1:
            break
    box[0] = 0x63
    return box


_SBOX = _sbox()


def _xtime(value: int) -> int:
    return ((value << 1) ^ (0x1B if value & 0x80 else 0)) & 0xFF


# T-tables: SubBytes, ShiftRows and MixColumns for one byte of a column, as a 32-bit word.
_T0 = []
for _s in _SBOX:
    _s2 = _xtime(_s)
    _T0.append((_s2 << 24) | (_s << 16) | (_s << 8) | (_s2 ^ _s))
_T1 = [((w >> 8) | (w << 24)) & 0xFFFFFFFF for w in _T0]
_T2 = [((w >> 16) | (w << 16)) & 0xFFFFFFFF for w in _T0]
_T3 = [((w >> 24) | (w << 8)) & 0xFFFFFFFF for w in _T0]


def _expand_key(key: bytes) -> list[int]:
    """The round keys of AES-256 as 60 words."""
    words = [int.from_bytes(key[i : i + 4], "big") for i in range(0, 32, 4)]
    rcon = 1
    for i in range(8, 60):
        word = words[i - 1]
        if i % 8 == 0:
            word = ((word << 8) | (word >> 24)) & 0xFFFFFFFF
            word = (
                (_SBOX[word >> 24] << 24)
                | (_SBOX[(word >> 16) & 0xFF] << 16)
                | (_SBOX[(word >> 8) & 0xFF] << 8)
                | _SBOX[word & 0xFF]
            ) ^ (rcon << 24)
            rcon = _xtime(rcon)
        elif i % 8 == 4:
            word = (
                (_SBOX[word >> 24] << 24)
                | (_SBOX[(word >> 16) & 0xFF] << 16)
                | (_SBOX[(word >> 8) & 0xFF] << 8)
                | _SBOX[word & 0xFF]
            )
        words.append(words[i - 8] ^ word)
    return words


def _encrypt_block(round_keys: list[int], block: int) -> int:
    """One 128-bit block through the 14 rounds."""
    s0 = (block >> 96) ^ round_keys[0]
    s1 = ((block >> 64) & 0xFFFFFFFF) ^ round_keys[1]
    s2 = ((block >> 32) & 0xFFFFFFFF) ^ round_keys[2]
    s3 = (block & 0xFFFFFFFF) ^ round_keys[3]
    t0, t1, t2, t3 = _T0, _T1, _T2, _T3
    for r in range(1, 14):
        k = 4 * r
        s0, s1, s2, s3 = (
            t0[s0 >> 24] ^ t1[(s1 >> 16) & 0xFF] ^ t2[(s2 >> 8) & 0xFF] ^ t3[s3 & 0xFF] ^ round_keys[k],
            t0[s1 >> 24] ^ t1[(s2 >> 16) & 0xFF] ^ t2[(s3 >> 8) & 0xFF] ^ t3[s0 & 0xFF] ^ round_keys[k + 1],
            t0[s2 >> 24] ^ t1[(s3 >> 16) & 0xFF] ^ t2[(s0 >> 8) & 0xFF] ^ t3[s1 & 0xFF] ^ round_keys[k + 2],
            t0[s3 >> 24] ^ t1[(s0 >> 16) & 0xFF] ^ t2[(s1 >> 8) & 0xFF] ^ t3[s2 & 0xFF] ^ round_keys[k + 3],
        )
    box = _SBOX
    out = 0
    for word, key in (
        ((box[s0 >> 24] << 24) | (box[(s1 >> 16) & 0xFF] << 16) | (box[(s2 >> 8) & 0xFF] << 8) | box[s3 & 0xFF], 56),
        ((box[s1 >> 24] << 24) | (box[(s2 >> 16) & 0xFF] << 16) | (box[(s3 >> 8) & 0xFF] << 8) | box[s0 & 0xFF], 57),
        ((box[s2 >> 24] << 24) | (box[(s3 >> 16) & 0xFF] << 16) | (box[(s0 >> 8) & 0xFF] << 8) | box[s1 & 0xFF], 58),
        ((box[s3 >> 24] << 24) | (box[(s0 >> 16) & 0xFF] << 16) | (box[(s1 >> 8) & 0xFF] << 8) | box[s2 & 0xFF], 59),
    ):
        out = (out << 32) | (word ^ round_keys[key])
    return out


# -- GCM (SP 800-38D) ----------------------------------------------------------------------

#: The field's reduction, x^128 = x^7 + x^2 + x + 1, in GCM's reflected bit order.
_R = 0xE1 << 120


class _Ghash:
    """GHASH with Shoup's 4-bit tables: sixteen multiples of H and the reduction of a nibble."""

    def __init__(self, h: int) -> None:
        self.table = [0] * 16
        self.table[8] = h
        for i in (4, 2, 1):
            value = self.table[i * 2]
            self.table[i] = (value >> 1) ^ _R if value & 1 else value >> 1
        for i in (2, 4, 8):
            for j in range(1, i):
                self.table[i + j] = self.table[i] ^ self.table[j]

    def multiply(self, x: int) -> int:
        table = self.table
        z = 0
        for shift in range(0, 128, 4):
            nibble = (x >> shift) & 0xF
            low = z & 0xF
            z = (z >> 4) ^ _NIBBLE_REDUCTION[low]
            z ^= table[nibble]
        return z


def _nibble_reduction() -> list[int]:
    """What shifting four bits out of the low end adds back at the top."""
    result = []
    for low in range(16):
        value = 0
        for bit in range(4):
            if (low >> bit) & 1:
                value ^= _R >> (3 - bit)
        result.append(value)
    return result


_NIBBLE_REDUCTION = _nibble_reduction()


def _ghash(hasher: _Ghash, aad: bytes, ciphertext: bytes) -> int:
    y = 0
    for data in (aad, ciphertext):
        for i in range(0, len(data), 16):
            block = data[i : i + 16].ljust(16, b"\0")
            y = hasher.multiply(y ^ int.from_bytes(block, "big"))
    lengths = (len(aad) * 8 << 64) | (len(ciphertext) * 8)
    return hasher.multiply(y ^ lengths)


def _ctr(round_keys: list[int], counter: int, data: bytes) -> bytes:
    """GCTR: the data XORed with the encrypted counter, its last 32 bits counting up."""
    out = bytearray()
    prefix = counter & ~0xFFFFFFFF
    count = counter & 0xFFFFFFFF
    for i in range(0, len(data), 16):
        stream = _encrypt_block(round_keys, prefix | count).to_bytes(16, "big")
        chunk = data[i : i + 16]
        out += bytes(a ^ b for a, b in zip(chunk, stream))
        count = (count + 1) & 0xFFFFFFFF
    return bytes(out)


def _gcm(key: bytes, iv: bytes, aad: bytes, data: bytes, decrypt: bool, tag: bytes = b"") -> tuple[bytes, bytes]:
    round_keys = _expand_key(key)
    hasher = _Ghash(_encrypt_block(round_keys, 0))
    if len(iv) == 12:
        j0 = (int.from_bytes(iv, "big") << 32) | 1
    else:
        j0 = _ghash(hasher, b"", iv)
    if decrypt:
        expected = (_encrypt_block(round_keys, j0) ^ _ghash(hasher, aad, data)).to_bytes(16, "big")[: len(tag)]
        if not tag or not hmac.compare_digest(expected, tag):
            raise DecryptionError("Decryption failed. Invalid password or data integrity check failed.")
        return _ctr(round_keys, j0 + 1, data), tag
    ciphertext = _ctr(round_keys, j0 + 1, data)
    return ciphertext, (_encrypt_block(round_keys, j0) ^ _ghash(hasher, aad, ciphertext)).to_bytes(16, "big")


# -- ORBAT Mapper's files ------------------------------------------------------------------


def is_encrypted(data) -> bool:
    return isinstance(data, dict) and data.get("type") == ENCRYPTED_TYPE


def _derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, 32)


def _json(value) -> bytes:
    """JSON.stringify: compact, characters as they are, an undefined header left out."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _aad(version, header) -> bytes:
    return _json({"version": version, **({} if header is None else {"header": header})})


def decrypt_scenario(encrypted: dict, password: str) -> dict:
    """decryptScenario: the scenario inside, or DecryptionError for a wrong password or a
    changed file."""
    try:
        settings = encrypted["crypto"]
        salt = base64.b64decode(settings["salt"])
        iv = base64.b64decode(settings["iv"])
        sealed = base64.b64decode(encrypted["ciphertext"])
        iterations = int(settings["iterations"])
    except (KeyError, TypeError, ValueError) as error:
        raise DecryptionError("Decryption failed. Invalid password or data integrity check failed.") from error
    key = _derive_key(password, salt, iterations)
    plaintext, _tag = _gcm(
        key, iv, _aad(encrypted.get("version"), encrypted.get("header")), sealed[:-16], True, sealed[-16:]
    )
    try:
        return json.loads(plaintext.decode("utf-8"))
    except ValueError as error:
        raise DecryptionError("Decryption failed. Invalid password or data integrity check failed.") from error


def encrypt_scenario(scenario: dict, password: str, header: dict | None = None) -> dict:
    """encryptScenario: the scenario sealed with a fresh salt and IV."""
    salt = os.urandom(SALT_LENGTH)
    iv = os.urandom(IV_LENGTH)
    key = _derive_key(password, salt, DEFAULT_ITERATIONS)
    ciphertext, tag = _gcm(key, iv, _aad(ENCRYPTION_VERSION, header), _json(scenario), False)
    encrypted = {
        "type": ENCRYPTED_TYPE,
        "version": ENCRYPTION_VERSION,
        "ciphertext": base64.b64encode(ciphertext + tag).decode("ascii"),
        "crypto": {
            "algorithm": "AES-GCM",
            "iv": base64.b64encode(iv).decode("ascii"),
            "salt": base64.b64encode(salt).decode("ascii"),
            "iterations": DEFAULT_ITERATIONS,
            "keySize": 256,
        },
    }
    if header is not None:
        encrypted["header"] = header
    return encrypted
