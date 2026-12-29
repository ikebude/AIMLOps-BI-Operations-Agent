"""Paystack webhook signatures: the new timed header and the older one."""

import hashlib
import hmac

from src.bi_agent.paystack_sig import parse, sign, verify

BODY = b'{"event":"charge.success","data":{"reference":"r1"}}'
WHSEC = "whsec_test_abc"
SK = "sk_test_xyz"


def _new(stamp, secret=WHSEC, body=BODY, wid="whk_1"):
    return f"t={stamp},v1={wid}:{sign(body, secret, stamp)}"


def test_new_header_accepted_within_five_minutes():
    assert verify(BODY, new_header=_new(1000), webhook_secret=WHSEC, now=1000 + 299)


def test_old_new_header_is_refused_as_a_replay():
    assert not verify(BODY, new_header=_new(1000), webhook_secret=WHSEC, now=1000 + 301)


def test_tampered_body_or_wrong_secret_is_refused():
    assert not verify(BODY + b" ", new_header=_new(1000), webhook_secret=WHSEC, now=1000)
    assert not verify(BODY, new_header=_new(1000, secret="whsec_other"), webhook_secret=WHSEC, now=1000)


def test_any_of_several_signatures_during_rotation():
    header = f"t=1000,v1=whk_old:{'0' * 128},v1=whk_new:{sign(BODY, WHSEC, 1000)}"
    assert verify(BODY, new_header=header, webhook_secret=WHSEC, now=1000)
    assert parse(header)[0] == 1000 and len(parse(header)[1]) == 2


def test_legacy_header_still_works_as_fallback():
    legacy = hmac.new(SK.encode(), BODY, hashlib.sha512).hexdigest()
    assert verify(BODY, legacy_header=legacy, secret_key=SK)
    assert verify(BODY, new_header="t=1,v1=x:bad", legacy_header=legacy, webhook_secret=WHSEC, secret_key=SK, now=1)
    assert not verify(BODY, legacy_header="0" * 128, secret_key=SK)


def test_nothing_configured_or_nothing_sent_is_refused():
    assert not verify(BODY)
    assert not verify(BODY, new_header=_new(1000), now=1000)  # no webhook secret set
    assert not verify(BODY, new_header="garbage", webhook_secret=WHSEC)
