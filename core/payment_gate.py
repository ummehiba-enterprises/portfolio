"""HMAC-authenticated, expiring deal approval gate."""
import hashlib,hmac,json,time
from base64 import urlsafe_b64encode,urlsafe_b64decode

def issue_token(deal_id:str,secret:str,ttl_seconds:int=172800,now:int|None=None)->str:
    if not secret or not 1<=ttl_seconds<=172800: raise ValueError("secret required; TTL must be <=48h")
    payload=json.dumps({"deal_id":deal_id,"exp":(now or int(time.time()))+ttl_seconds},sort_keys=True,separators=(",",":")).encode()
    body=urlsafe_b64encode(payload).rstrip(b"=")
    sig=hmac.new(secret.encode(),body,hashlib.sha256).digest()
    return (body+b"."+urlsafe_b64encode(sig).rstrip(b"=")).decode()

def verify_token(token:str,secret:str,now:int|None=None)->str|None:
    try:
        body,sig=token.encode().split(b".",1)
        raw=urlsafe_b64decode(sig+b"="*(-len(sig)%4))
        if not hmac.compare_digest(raw,hmac.new(secret.encode(),body,hashlib.sha256).digest()): return None
        data=json.loads(urlsafe_b64decode(body+b"="*(-len(body)%4)))
        if int(data["exp"]) < (now or int(time.time())): return None
        return str(data["deal_id"])
    except (ValueError,KeyError,TypeError,json.JSONDecodeError): return None
