"""TOTP (RFC 6238) and recovery codes: app.services.two_factor."""
import base64
import hashlib
from types import SimpleNamespace

from app.services import two_factor as tf

# RFC 6238 appendix B: the SHA1 seed "12345678901234567890", 8 digits.
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


def test_rfc6238_vectors():
    for t, expected in [(59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
                        (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130")]:
        assert tf.code_at(RFC_SECRET, t // 30, digits=8, digest=hashlib.sha1) == expected


def test_window_and_format():
    secret = tf.new_secret()
    now = 1_700_000_000.0
    step = tf.current_step(now)
    assert tf.matching_step(secret, tf.code_at(secret, step), now) == step
    assert tf.matching_step(secret, tf.code_at(secret, step - 1), now) == step - 1  # 30 s late
    assert tf.matching_step(secret, tf.code_at(secret, step + 1), now) == step + 1  # clock ahead
    assert tf.matching_step(secret, tf.code_at(secret, step - 2), now) is None
    code = tf.code_at(secret, step)
    assert tf.matching_step(secret, f"{code[:3]} {code[3:]}", now) == step  # "123 456" as apps show it
    assert tf.matching_step(secret, "abcdef", now) is None
    assert tf.matching_step(secret, "", now) is None


def _user():
    return SimpleNamespace(totp_secret=None, totp_enabled_at=None, totp_last_step=None, totp_recovery_hashes=None,
                           totp_failures=0, totp_locked_until=None)


def test_a_code_works_once():
    user = _user()
    secret = tf.new_secret()
    tf.turn_on(user, secret, tf.current_step() - 5)
    code = tf.code_at(secret, tf.current_step())
    assert tf.check(user, code) == "totp"
    assert tf.check(user, code) is None  # replayed


def test_recovery_codes_work_once_in_any_case_or_spacing():
    user = _user()
    codes = tf.turn_on(user, tf.new_secret(), 0)
    assert len(codes) == 10 and len(set(codes)) == 10
    assert all(len(c) == 11 and c[5] == "-" for c in codes)
    assert codes[0] not in str(user.totp_recovery_hashes)  # only hashes are kept
    assert tf.check(user, codes[0].upper().replace("-", " ")) == "recovery"
    assert tf.check(user, codes[0]) is None
    assert len(user.totp_recovery_hashes) == 9


def test_off():
    user = _user()
    assert tf.check(user, "123456") is None
    tf.turn_on(user, tf.new_secret(), 0)
    assert tf.enabled(user)
    tf.turn_off(user)
    assert not tf.enabled(user) and user.totp_recovery_hashes is None


def test_otpauth_uri_and_qr():
    uri = tf.otpauth_uri("JBSWY3DPEHPK3PXP", "a+b@example.com")
    assert uri.startswith("otpauth://totp/Backoffice%3Aa%2Bb%40example.com?")
    assert "secret=JBSWY3DPEHPK3PXP" in uri and "issuer=Backoffice" in uri
    assert tf.qr_svg(uri).startswith("<svg")


def test_wrong_codes_lock_then_a_right_one_resets_the_count():
    user = _user()
    secret = tf.new_secret()
    tf.turn_on(user, secret, 0)
    for _ in range(tf.MAX_FAILURES - 1):
        assert tf.check(user, "000000") is None
    assert user.totp_failures == tf.MAX_FAILURES - 1 and not tf.locked(user)
    assert tf.check(user, tf.code_at(secret, tf.current_step())) == "totp"
    assert user.totp_failures == 0
    for _ in range(tf.MAX_FAILURES):
        tf.check(user, "000000")
    assert tf.locked(user)
    assert tf.check(user, tf.code_at(secret, tf.current_step() + 1)) is None  # refused while locked
