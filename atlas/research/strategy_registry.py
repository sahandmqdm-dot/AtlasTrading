"""Immutable strategy identities and fail-closed evaluation provenance (research only)."""
from __future__ import annotations
import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path


class RegistryConflictError(ValueError):
    """Immutable strategy version or evaluation identity conflicts."""


class EvidenceIntegrityError(ValueError):
    """Evaluation provenance is incomplete or reuses forbidden evidence."""


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

def _fingerprint(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()

def _timestamp(value, name):
    if not isinstance(value, str):
        raise EvidenceIntegrityError(f"{name} must be ISO timestamp string")
    try: parsed=datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc: raise EvidenceIntegrityError(f"Invalid {name}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise EvidenceIntegrityError(f"{name} must be timezone-aware")
    return parsed


class StrategyRegistry:
    """SQLite registry. Version fingerprints and evaluation evidence are immutable."""
    def __init__(self, path):
        self.path=str(path); Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS strategies (strategy_id TEXT NOT NULL, version TEXT NOT NULL, config_json TEXT NOT NULL, config_hash TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(strategy_id,version))")
            db.execute("CREATE TABLE IF NOT EXISTS evaluations (evaluation_id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, version TEXT NOT NULL, dataset_hash TEXT NOT NULL, dataset_json TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL, oos INTEGER NOT NULL, costs_included INTEGER NOT NULL, evidence_json TEXT NOT NULL, created_at TEXT NOT NULL, FOREIGN KEY(strategy_id,version) REFERENCES strategies(strategy_id,version))")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_eval_dataset_strategy ON evaluations(strategy_id,version,dataset_hash)")
    def _db(self):
        db=sqlite3.connect(self.path,timeout=10); db.execute("PRAGMA foreign_keys=ON"); return db
    def register(self, strategy_id, version, config):
        if not isinstance(strategy_id,str) or not strategy_id.strip() or not isinstance(version,str) or not version.strip():
            raise ValueError("strategy_id and version must be non-empty strings")
        config_json=_canonical(config); digest=_fingerprint(config)
        now=datetime.now().astimezone().isoformat()
        with self._db() as db:
            old=db.execute("SELECT config_json,config_hash FROM strategies WHERE strategy_id=? AND version=?",(strategy_id,version)).fetchone()
            if old:
                if old!=(config_json,digest): raise RegistryConflictError("Strategy version is immutable; increment version")
                return digest
            db.execute("INSERT INTO strategies VALUES(?,?,?,?,?)",(strategy_id,version,config_json,digest,now))
        return digest
    def record_evaluation(self, *, evaluation_id, strategy_id, version, dataset_manifest,
                         start_at, end_at, oos, costs_included, evidence):
        if not isinstance(evaluation_id,str) or not evaluation_id.strip(): raise ValueError("evaluation_id required")
        if not isinstance(oos,bool) or not isinstance(costs_included,bool): raise ValueError("oos and costs_included must be boolean")
        start=_timestamp(start_at,"start_at"); end=_timestamp(end_at,"end_at")
        if start>=end: raise EvidenceIntegrityError("Evaluation start must precede end")
        if not oos: raise EvidenceIntegrityError("In-sample evaluation cannot be recorded as acceptance evidence")
        if not costs_included: raise EvidenceIntegrityError("Evaluation must include transaction cost assumptions")
        if not isinstance(dataset_manifest,dict) or not dataset_manifest: raise EvidenceIntegrityError("Dataset manifest required")
        if not isinstance(evidence,dict) or not evidence: raise EvidenceIntegrityError("Evidence report required")
        dataset_json=_canonical(dataset_manifest); dataset_hash=_fingerprint(dataset_manifest); evidence_json=_canonical(evidence)
        with self._db() as db:
            if not db.execute("SELECT 1 FROM strategies WHERE strategy_id=? AND version=?",(strategy_id,version)).fetchone():
                raise EvidenceIntegrityError("Unknown strategy version; register it first")
            try:
                db.execute("INSERT INTO evaluations VALUES(?,?,?,?,?,?,?,?,?,?,?)",(evaluation_id,strategy_id,version,dataset_hash,dataset_json,start.isoformat(),end.isoformat(),1,1,evidence_json,datetime.now().astimezone().isoformat()))
            except sqlite3.IntegrityError as exc:
                raise RegistryConflictError("Duplicate evaluation ID or dataset reuse for this strategy version") from exc
        return {"evaluation_id":evaluation_id,"strategy_id":strategy_id,"version":version,"dataset_fingerprint":dataset_hash,"status":"RECORDED_RESEARCH_ONLY","oos":True,"costs_included":True,"advisory_only":True}
    def list_evaluations(self, strategy_id, version):
        with self._db() as db:
            rows=db.execute("SELECT evaluation_id,dataset_hash,start_at,end_at,oos,costs_included,evidence_json FROM evaluations WHERE strategy_id=? AND version=? ORDER BY created_at",(strategy_id,version)).fetchall()
        return [{"evaluation_id":r[0],"dataset_fingerprint":r[1],"start_at":r[2],"end_at":r[3],"oos":bool(r[4]),"costs_included":bool(r[5]),"evidence":json.loads(r[6])} for r in rows]
