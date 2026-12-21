"""Provider adapters are injected callables; no HTTP clients or sockets are created here."""
from dataclasses import dataclass
from typing import Callable, Iterable

@dataclass(frozen=True)
class Prospect:
    business_name: str
    website: str
    source: str

class Adapter:
    def __init__(self, name: str, search_fn: Callable[[str,int],Iterable[Prospect]]):
        self.name, self.search_fn = name, search_fn
    def search(self, query: str, limit: int = 20):
        return tuple(self.search_fn(query, limit))

class SerpApiAdapter(Adapter):
    def __init__(self, search_fn): super().__init__("serpapi", search_fn)
class GoogleCSEAdapter(Adapter):
    def __init__(self, search_fn): super().__init__("google_cse", search_fn)
class OverpassOSMAdapter(Adapter):
    def __init__(self, search_fn): super().__init__("overpass_osm", search_fn)
class DuckDuckGoAdapter(Adapter):
    def __init__(self, search_fn): super().__init__("duckduckgo", search_fn)

class Discovery:
    ORDER=("serpapi","google_cse","overpass_osm","duckduckgo")
    def __init__(self, adapters: dict[str,Adapter] | None = None): self.adapters=adapters or {}
    def search(self, query: str, limit: int = 20):
        if not 1 <= limit <= 100: raise ValueError("limit must be 1..100")
        results=[]; seen=set()
        for name in self.ORDER:
            adapter=self.adapters.get(name)
            if adapter is None: continue
            for prospect in adapter.search(query,limit):
                key=prospect.website.strip().lower().rstrip("/")
                if key and key not in seen:
                    seen.add(key); results.append(prospect)
                if len(results)>=limit: return results
        return results
