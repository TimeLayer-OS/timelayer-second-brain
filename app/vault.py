"""Authenticated local archive. No account, password escrow or network transport.

Wire profile 1: prefix || salt[16] || nonce[12] || AES-GCM(ZIP) || tag[16].
The complete fixed-size header is authenticated. Argon2id uses the second
RFC 9106 recommended profile (64 MiB, t=3, p=4). Every save gets a new salt.
Other modes, including managed access, must have their own format and policy.
"""
import getpass
import secrets
import sys
import warnings

PREFIX = b'TLBrain\x00\x01L'
HEADER = len(PREFIX) + 16 + 12
MAX_FILE = 1600 * 1024 * 1024


class VaultError(Exception):
    pass


def _provider():
    try:
        from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
        return Argon2id, AESGCM, InvalidTag, UnsupportedAlgorithm
    except ImportError:
        raise VaultError("Use python3 -IB with cryptography>=44 and Argon2id support. No archive written.") from None


def prompt(confirm):
    _provider()
    if not sys.stdin.isatty():
        raise VaultError('Use an interactive terminal for the archive passphrase.')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            value = getpass.getpass('Archive passphrase: ')
            if confirm:
                if len(value.strip()) < 16:
                    raise VaultError('Use at least 16 characters, preferably several random words.')
                if value != getpass.getpass('Confirm passphrase: '):
                    raise VaultError('Passphrases differ. Nothing written.')
        except (getpass.GetPassWarning, EOFError):
            raise VaultError('A terminal with hidden input is required.') from None
    return value.encode('utf-8')


def _aead(secret, salt):
    argon, cipher, _, unsupported = _provider()
    try:
        key = argon(salt=salt, length=32, iterations=3, lanes=4,
                    memory_cost=64 * 1024).derive(secret)
        return cipher(key)
    except unsupported:
        raise VaultError('Install a cryptography build with Argon2id and AES-GCM support.') from None


def seal(data, secret):
    if not isinstance(secret, bytes) or len(secret.decode('utf-8').strip()) < 16:
        raise VaultError('Use a long, unique passphrase of at least 16 characters.')
    if len(data) + HEADER + 16 > MAX_FILE:
        raise VaultError('Snapshot too large for this format.')
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    header = PREFIX + salt + nonce
    return header + _aead(secret, salt).encrypt(nonce, data, header)


def unseal(data, secret):
    if not (HEADER + 16 < len(data) <= MAX_FILE and data.startswith(PREFIX)):
        raise VaultError('Unknown or incomplete local archive. No alternate access mode is tried.')
    header = data[:HEADER]
    invalid = _provider()[2]
    try:
        return _aead(secret, header[-28:-12]).decrypt(header[-12:], data[HEADER:], header)
    except invalid:
        raise VaultError('Cannot authenticate the archive. Check the file and passphrase.') from None
