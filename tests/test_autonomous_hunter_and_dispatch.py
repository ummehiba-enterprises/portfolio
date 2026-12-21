from core.hunter_discovery import HunterDiscoveryEngine, _business_domain_context
from core.sales_orchestrator import LeadStagingError
from core.outbound_dispatcher import email_hash

class FakeResolver:
    def resolve(self, domain, record_type, lifetime):
        if domain == "invalid.example": raise Exception("NXDOMAIN")
        return [type("MX", (), {"exchange":"mx.example.test."})()]

class FakeDB:
    def __init__(self): self.leads=[]; self.ledger=[]; self.supp=[]
    def request(self, table, *, method="GET", query="", body=None, prefer="return=representation"):
        if table=="suppression_list": return self.supp
        if table=="outbound_delivery_ledger": return self.ledger
        if table=="platform_leads" and method=="POST":
            row={**body,"id":str(len(self.leads)+1)}; self.leads.append(row); return [row]
        return []

def test_founder_gmail_requires_public_commercial_context():
    assert _business_domain_context("founder@gmail.com","https://acme.example",True)
    assert not _business_domain_context("founder@gmail.com","",False)
    assert not _business_domain_context("founder@gmail.com","https://acme.example",False)

def test_extracts_public_contact_and_founder_mailbox():
    engine=HunterDiscoveryEngine(db=FakeDB(),env={},http_get=lambda url:'<footer>Founder: founder@gmail.com</footer>')
    rows=engine._extract({"url":"https://acme.example","title":"Acme SaaS","source":"serpapi"})
    assert any(x["email"]=="founder@gmail.com" for x in rows)

def test_mx_gate_rejects_bogus_domain():
    from core.sales_orchestrator import verify_domain_mx
    import dns.resolver
    class NoMX:
        def resolve(self,*args,**kwargs): raise dns.resolver.NXDOMAIN
    try:
        verify_domain_mx("owner@invalid.example",resolver=NoMX())
        assert False, "bogus domain must fail closed"
    except LeadStagingError as exc:
        assert "MX_NOT_VERIFIED" in str(exc)

def test_email_hash_is_stable():
    assert email_hash("Person@Example.com")==email_hash("person@example.com")
