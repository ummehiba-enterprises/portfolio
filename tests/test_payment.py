from core.payment_gate import issue_token, verify_token

def test_deal_approval_hmac_and_expiry():
    token=issue_token("deal-42","test-secret",ttl_seconds=60,now=1000)
    assert verify_token(token,"test-secret",now=1059)=="deal-42"
    assert verify_token(token,"wrong-secret",now=1059) is None
    assert verify_token(token,"test-secret",now=1061) is None

def test_token_rejects_tampering():
    token=issue_token("deal-42","test-secret",ttl_seconds=60,now=1000)
    altered=token[:-1]+("A" if token[-1]!="A" else "B")
    assert verify_token(altered,"test-secret",now=1010) is None
