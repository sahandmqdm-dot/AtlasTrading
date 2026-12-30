from dataclasses import dataclass,asdict
from datetime import datetime,timezone
@dataclass(frozen=True,slots=True)
class HealthReport:
    status:str
    timestamp:str
    storage_integrity:str
    trading_enabled:bool
    private_account_api:bool
    readiness:str
    blockers:tuple[str,...]
def build_health(store,config,dependencies_ready=False):
    integrity=store.integrity_check()
    blockers=[]
    if integrity!="ok": blockers.append("STORAGE_INTEGRITY_FAILED")
    if not dependencies_ready: blockers.append("INGESTION_ADAPTER_NOT_ACTIVATED")
    if config.get("trading_enabled") is not False: blockers.append("TRADING_INVARIANT_VIOLATION")
    if config.get("private_account_api") is not False: blockers.append("PRIVATE_API_INVARIANT_VIOLATION")
    return HealthReport("OK" if integrity=="ok" else "ERROR",
      datetime.now(timezone.utc).isoformat(timespec="seconds"),integrity,
      config.get("trading_enabled",False),config.get("private_account_api",False),
      "READY" if not blockers else "NOT_READY",tuple(blockers))