"""Rolling hard-bounce breaker; rates at or above the threshold fail closed."""
from collections import deque
from time import time

DEFAULT_BOUNCE_THRESHOLD = 0.02  # 2.00%; inclusive trip boundary

class BounceCircuitBreaker:
    def __init__(self,threshold:float=DEFAULT_BOUNCE_THRESHOLD,window_seconds:int=86400):
        if not 0 < threshold <= 1: raise ValueError("threshold must be in (0,1]")
        self.threshold=threshold; self.window_seconds=window_seconds; self.events=deque()
    def record(self,hard_bounce:bool,at:float|None=None):
        now=time() if at is None else at
        self.events.append((now,bool(hard_bounce))); self._trim(now)
    def _trim(self,now):
        while self.events and self.events[0][0] < now-self.window_seconds: self.events.popleft()
    def is_open(self,at:float|None=None):
        now=time() if at is None else at; self._trim(now)
        return bool(self.events) and sum(1 for _,bad in self.events if bad)/len(self.events) >= self.threshold
