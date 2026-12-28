"""One-worker durable write journal. Never store raw arguments or credentials."""

import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from ..core import persistent_settings
from .dispatch import QueryError

RETENTION = 7 * 86400
VERSION = 1


def fingerprint(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def receipt_reference(key: str) -> str:
    """Correlate operator output and activity without logging a write key."""
    return fingerprint(key)[:16]


class Relationship(BaseModel):
    count: int
    ids: list[str] = Field(max_length=100)
    truncated: bool


class DependencyEvidence(BaseModel):
    check_dependents: bool
    relationships: dict[str, Relationship]
    location_override: str | None = None

    @classmethod
    def from_facts(cls, facts: dict[str, Any]) -> DependencyEvidence:
        # Preserve the existing flat, offline-readable journal. Never expose arbitrary facts.
        return cls(
            check_dependents=facts["check_dependents"],
            location_override=facts.get("location_override"),
            relationships={
                name: Relationship(ids=facts[name], count=facts[name + "_count"], truncated=facts[name + "_truncated"])
                for name in ("children", "overrides", "attachments", "maintenance", "child_tags", "assignments")
                if name in facts
            },
        )


class Outcome(BaseModel):
    """The same bounded public result is used for first delivery and replay."""

    model_config = ConfigDict(extra="forbid")
    _saved_name: str | None = PrivateAttr(default=None)  # transient, excluded from wire and journal
    status: Literal["completed", "rejected", "in_progress", "created_incomplete", "outcome_unknown", "partial"]
    id: str | None = None
    attachment_id: str | None = None
    changed_fields: list[str] = []
    purchase_price: float | None = None
    quantity_change: dict[str, float] | None = None
    tag_ids: list[str] | None = None
    tag_count: int | None = None
    tags_truncated: bool | None = None
    items_updated: int | None = None
    message: str = ""
    retry_after_seconds: int | None = None
    dependencies: DependencyEvidence | None = Field(default=None, exclude_if=lambda v: v is None)
    reason: Literal["dependent_effects_unverified", "mutation_unconfirmed"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    verified_fields: list[str] | None = Field(default=None, exclude_if=lambda v: v is None)


class Conflict(QueryError):
    pass


class StoreUnavailable(QueryError):
    pass


class Receipts:
    """Short local transactions only. Admission and owner changes happen on the event loop."""

    @staticmethod
    def default_path() -> Path:
        return persistent_settings.DATA_DIR / "inventory-receipts.sqlite3"

    def __init__(self, path: Path | None = None):
        self.path = path or self.default_path()
        self._lock = FileLock(str(self.path) + ".lock", timeout=0, thread_local=False)
        self.owners: set[str] = set()
        self.db: sqlite3.Connection | None = None

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None

        self._lock.release()

    def recover(self) -> None:
        """Recover ownerless reservations before serving any new writes."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._lock.acquire()
        except Timeout:
            raise RuntimeError(
                "Another Companion process owns this receipt database. Run one worker per data directory."
            ) from None
        if self.path.exists():
            self._transaction(lambda _: None)

    def _open(self) -> sqlite3.Connection:
        if self.db is None:
            if self.owners:
                raise StoreUnavailable("Waiting for active writes to drain.")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=0.25)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                        uuid TEXT PRIMARY KEY, version INTEGER NOT NULL, binding TEXT NOT NULL,
                        instance TEXT NOT NULL, owner TEXT NOT NULL, collection TEXT NOT NULL,
                        operation TEXT NOT NULL, created REAL NOT NULL, finished REAL,
                        state TEXT NOT NULL, facts TEXT NOT NULL DEFAULT '{}', result TEXT)""")
                    # No live owners. This covers restart and recovery after a failed commit.
                    db.execute("UPDATE receipts SET state='outcome_unknown' WHERE state='active'")
            except BaseException:
                db.close()
                raise
            self.db = db
        return self.db

    def _transaction(self, action):
        try:
            db = self._open()
            with db:
                return action(db)
        except OSError, sqlite3.Error:
            if self.db is not None:
                self.db.close()
                self.db = None
            raise StoreUnavailable(
                "Receipt storage unavailable. Check storage before retrying with the same key."
            ) from None

    def reserve(
        self,
        key: str,
        binding: str,
        instance: str,
        owner: str,
        group: str,
        operation: str,
        *,
        lookup_only: bool = False,
        facts: dict[str, Any] | None = None,
    ) -> Outcome | None:
        def run(db):
            now = time.time()
            db.execute("DELETE FROM receipts WHERE finished < ?", (now - RETENTION,))
            if not lookup_only:
                inserted = db.execute(
                    """INSERT INTO receipts
                    (uuid,version,binding,instance,owner,collection,operation,created,state,facts)
                    VALUES (?,?,?,?,?,?,?,?,'active',?) ON CONFLICT(uuid) DO NOTHING""",
                    (key, VERSION, binding, instance, owner, group, operation, now, json.dumps(facts or {})),
                )
                if inserted.rowcount:
                    return None
            return self._lookup(db, key, binding)

        result = self._transaction(run)
        if result is None and not lookup_only:
            self.owners.add(key)
        return result

    def lookup(self, key: str, binding: str) -> Outcome | None:
        return self._transaction(lambda db: self._lookup(db, key, binding))

    @staticmethod
    def _lookup(db: sqlite3.Connection, key: str, binding: str) -> Outcome | None:
        row = db.execute("SELECT * FROM receipts WHERE uuid=?", (key,)).fetchone()
        if row is None:
            return None
        if row["version"] != VERSION:
            raise Conflict("Unsupported receipt version. Operator review required.")
        if binding != row["binding"]:
            raise Conflict("The idempotency key is already bound to another request.")
        if row["state"] == "active":
            return Outcome(
                status="in_progress", retry_after_seconds=2, message="Retry with the same arguments and key."
            )
        if row["result"]:
            return Outcome.model_validate_json(row["result"])
        return uncertain(json.loads(row["facts"]))

    def checkpoint(self, key: str, facts: dict[str, Any]) -> None:
        def save(db):
            if not db.execute(
                "UPDATE receipts SET facts=? WHERE uuid=? AND state='active'", (json.dumps(facts), key)
            ).rowcount:
                raise sqlite3.IntegrityError("Missing reservation")

        self._transaction(save)

    def finish(self, key: str, result: Outcome) -> None:
        def save(db):
            finished = None if result.status == "outcome_unknown" else time.time()
            if not db.execute(
                "UPDATE receipts SET state=?, result=?, finished=? WHERE uuid=? AND state='active'",
                (result.status, result.model_dump_json(), finished, key),
            ).rowcount:
                raise sqlite3.IntegrityError("Missing reservation")

        self._transaction(save)


def uncertain(facts: dict[str, Any]) -> Outcome:
    return Outcome(
        status="outcome_unknown",
        id=facts.get("id"),
        attachment_id=facts.get("attachment_id"),
        reason="mutation_unconfirmed",
        dependencies=DependencyEvidence.from_facts(facts) if "check_dependents" in facts else None,
        message="Verify the original collection and affected records before any further change. Do not repeat.",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect or reconcile receipts locally with Companion stopped.")
    parser.add_argument("--db", type=Path, default=Receipts.default_path())
    parser.add_argument("--key", type=UUID)
    parser.add_argument("--resolve", choices=["completed", "rejected", "partial"])
    parser.add_argument("--entity-id")
    parser.add_argument("--attachment-id")
    parser.add_argument("--verified", action="store_true", help="I checked the target and dependent effects in Homebox")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Receipt database not found")
    with sqlite3.connect(args.db) as db:
        db.row_factory = sqlite3.Row
        if args.resolve:
            if not args.key or not args.verified:
                parser.error("Resolution requires --key and --verified")
            row = db.execute(
                "SELECT * FROM receipts WHERE uuid=? AND state='outcome_unknown' AND version=?",
                (str(args.key), VERSION),
            ).fetchone()
            if row is None:
                parser.error("No compatible unresolved receipt")
            facts = json.loads(row["facts"])
            if facts.get("id") and args.entity_id and args.entity_id != facts["id"]:
                parser.error("Cannot replace a checkpointed ID")
            attachment_id = facts.get("attachment_id")
            if args.attachment_id:
                if row["operation"] != "upload_attachment" or args.resolve != "completed":
                    parser.error("--attachment-id applies only to a verified completed upload")
                if attachment_id and args.attachment_id != attachment_id:
                    parser.error("Cannot replace a checkpointed attachment ID")
                if args.attachment_id in facts.get("before_attachments", []):
                    parser.error("Attachment already existed before this upload")
                attachment_id = args.attachment_id
            if row["operation"] == "upload_attachment" and args.resolve == "completed" and not attachment_id:
                parser.error("Verify the new attachment and supply --attachment-id")
            result = Outcome(
                status=args.resolve,
                id=facts.get("id") or args.entity_id,
                attachment_id=attachment_id,
                message="Operator verified. Inspect current detail.",
            )
            db.execute(
                "UPDATE receipts SET state=?, result=?, finished=? WHERE uuid=? AND state='outcome_unknown'",
                (result.status, result.model_dump_json(), time.time(), str(args.key)),
            )
        for row in db.execute(
            "SELECT * FROM receipts WHERE uuid=?" if args.key else "SELECT * FROM receipts WHERE finished IS NULL",
            (str(args.key),) if args.key else (),
        ):
            public = {k: row[k] for k in row.keys() if k != "binding"}
            public["receipt_ref"] = receipt_reference(row["uuid"])
            print(json.dumps(public))


if __name__ == "__main__":
    main()
