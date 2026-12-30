from enum import StrEnum
from time import monotonic, sleep
from threading import Lock

class CircuitState(StrEnum):
    CLOSED="CLOSED"
    OPEN="OPEN"
    HALF_OPEN="HALF_OPEN"

class CircuitBreaker:
    def __init__(self,failure_threshold=5,recovery_seconds=30):
        if failure_threshold<1 or recovery_seconds<=0: raise ValueError("invalid_breaker_config")
        self.threshold,self.recovery=failure_threshold,recovery_seconds
        self.failures=0; self.opened_at=None; self.state=CircuitState.CLOSED
        self._lock=Lock()
    def allow(self):
        with self._lock:
            if self.state==CircuitState.OPEN and monotonic()-self.opened_at>=self.recovery:
                self.state=CircuitState.HALF_OPEN
            return self.state!=CircuitState.OPEN
    def success(self):
        with self._lock:
            self.failures=0; self.opened_at=None; self.state=CircuitState.CLOSED
    def failure(self):
        with self._lock:
            self.failures+=1
            if self.state==CircuitState.HALF_OPEN or self.failures>=self.threshold:
                self.state=CircuitState.OPEN; self.opened_at=monotonic()

class TokenBucket:
    def __init__(self,rate_per_second,capacity):
        if rate_per_second<=0 or capacity<1: raise ValueError("invalid_bucket_config")
        self.rate,self.capacity=rate_per_second,float(capacity)
        self.tokens=float(capacity); self.updated=monotonic(); self._lock=Lock()
    def acquire(self,timeout=0):
        deadline=monotonic()+max(0,timeout)
        while True:
            with self._lock:
                now=monotonic()
                self.tokens=min(self.capacity,self.tokens+(now-self.updated)*self.rate)
                self.updated=now
                if self.tokens>=1:
                    self.tokens-=1; return True
            if monotonic()>=deadline: return False
            sleep(min(0.05,max(0,deadline-monotonic())))

def bounded_retry(operation,attempts=3,base_delay=0.25,max_delay=2.0,retry_on=(TimeoutError,ConnectionError)):
    if attempts<1: raise ValueError("attempts_must_be_positive")
    last=None
    for index in range(attempts):
        try: return operation()
        except retry_on as exc:
            last=exc
            if index+1<attempts: sleep(min(max_delay,base_delay*(2**index)))
    raise last