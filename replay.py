"""Signed alert replay and scope-selective verification for the classroom demo."""

from dataclasses import asdict, dataclass
import hashlib
import json
from threading import Lock

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


DEMO_DATE = "2027-01-15"
SOURCE = "WeatherGPT simulated issuer"
CUTOFF_TIME = f"{DEMO_DATE}T07:30:00+05:30"


def encode(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode()


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class Impact:
    city: str
    start: int
    end: int

    def overlaps(self, scope):
        return self.city == scope.city and self.start < scope.end and scope.start < self.end


@dataclass(frozen=True)
class Update:
    sequence: int
    bulletin: str
    predecessor: int | None
    before: Impact | None
    after: Impact | None
    hazard: str = "Thunderstorm"


@dataclass(frozen=True)
class Entry:
    sequence: int
    before: Impact | None
    after: Impact | None
    sha256: str

    def overlaps(self, scope):
        return any(item and item.overlaps(scope) for item in (self.before, self.after))


@dataclass(frozen=True)
class Snapshot:
    name: str
    cutoff: int
    entries: tuple[Entry, ...]
    manifest: bytes
    signature: bytes
    delivered: frozenset[int]
    tampered: frozenset[int] = frozenset()
    expired: bool = False


class Replay:
    scenarios = {
        "checkpoint": "Checkpoint only",
        "gap": "Two alert payloads missing",
        "move": "Warning moves to Varanasi",
        "cancel": "Warning is cancelled",
        "tampered": "Recovered payload fails digest verification",
        "manifest_gap": "Manifest entry is missing",
        "expired": "Source evidence is stale",
    }

    def __init__(self):
        self._signer = Ed25519PrivateKey.generate()
        self._verifier = self._signer.public_key()
        self._checkpoint = encode({"source": SOURCE, "epoch": 1, "sequence": 100, "active": []})
        self._checkpoint_signature = self._signer.sign(self._checkpoint)
        mirzapur = Impact("Mirzapur", 540, 660)
        varanasi = Impact("Varanasi", 540, 660)
        self._payloads = {
            update.sequence: encode(asdict(update))
            for update in (
                Update(101, "WX-101", None, None, mirzapur),
                Update(102, "WX-102", None, None, Impact("Prayagraj", 540, 660)),
                Update(103, "WX-101", 101, mirzapur, varanasi),
                Update(104, "WX-101", 103, varanasi, None),
            )
        }
        self._lock = Lock()
        self._state = self._build("gap")

    def _build(self, name):
        cutoff = {"checkpoint": 100, "move": 103, "cancel": 104}.get(name, 102)
        entries = []
        for sequence in range(101, cutoff + 1):
            if name == "manifest_gap" and sequence == 101:
                continue
            raw = self._payloads[sequence]
            update = json.loads(raw)
            entries.append(Entry(sequence, impact(update["before"]), impact(update["after"]), digest(raw)))
        manifest = manifest_bytes(cutoff, entries)
        delivered = frozenset({101}) if name in {"move", "cancel"} else frozenset()
        tampered = frozenset({101}) if name == "tampered" else frozenset()
        return Snapshot(
            name, cutoff, tuple(entries), manifest, self._signer.sign(manifest),
            delivered, tampered, name == "expired",
        )

    def status(self):
        with self._lock:
            snapshot = self._state
        positions = range(101, snapshot.cutoff + 1)
        return {
            "scenario": snapshot.name, "cutoff": snapshot.cutoff,
            "missing": sorted(set(positions) - snapshot.delivered), "scenarios": self.scenarios,
            "fixture_date": DEMO_DATE, "source": SOURCE,
        }

    def set_scenario(self, name):
        snapshot = self._build(name)
        with self._lock:
            self._state = snapshot
        return self.status()

    def _manifest_problem(self, snapshot):
        try:
            self._verifier.verify(self._checkpoint_signature, self._checkpoint)
            self._verifier.verify(snapshot.signature, snapshot.manifest)
        except InvalidSignature:
            return "Signature verification failed."
        if snapshot.manifest != manifest_bytes(snapshot.cutoff, snapshot.entries):
            return "Manifest entries do not match the signed record."
        if tuple(entry.sequence for entry in snapshot.entries) != tuple(range(101, snapshot.cutoff + 1)):
            return "The signed manifest has a sequence gap. The missing impact is unknown."
        if snapshot.expired:
            return "The simulated source cutoff is stale."
        return None

    def _scope_version(self, snapshot, scope):
        problem = self._manifest_problem(snapshot)
        if problem:
            return problem, snapshot.manifest
        return tuple(
            (entry.sequence, entry.sha256, entry.sequence in snapshot.delivered,
             entry.sequence in snapshot.tampered)
            for entry in snapshot.entries if entry.overlaps(scope)
        )

    def _project(self, snapshot, scope, full_replay=False):
        result = {
            "status": "unverified", "alerts": [], "recovered": [], "requested": [],
            "skipped": [], "cutoff": snapshot.cutoff, "checked_as_of": CUTOFF_TIME,
            "signature_verified": True, "manifest_complete": False,
            "source": SOURCE, "scope": asdict(scope), "payload_bytes": 0,
            "full_replay_payload_bytes": None, "manifest_bytes": len(snapshot.manifest) + len(snapshot.signature),
        }
        problem = self._manifest_problem(snapshot)
        if problem:
            result["signature_verified"] = problem not in {"Signature verification failed.", "Manifest entries do not match the signed record."}
            result["manifest_complete"] = snapshot.expired
            return {**result, "reason": problem}
        result["manifest_complete"] = True
        result["full_replay_payload_bytes"] = sum(
            len(self._payloads[entry.sequence]) for entry in snapshot.entries
            if entry.sequence not in snapshot.delivered
        )
        relevant = [entry for entry in snapshot.entries if entry.overlaps(scope)]
        result["skipped"] = [
            entry.sequence for entry in snapshot.entries
            if entry not in relevant and entry.sequence not in snapshot.delivered
        ]
        active = {}
        for entry in snapshot.entries if full_replay else relevant:
            sequence = entry.sequence
            raw = self._payloads[sequence]
            if sequence not in snapshot.delivered:
                result["requested"].append(sequence)
                if sequence in snapshot.tampered:
                    raw = raw.replace(b"Thunderstorm", b"Heavy rainfall", 1)
                result["payload_bytes"] += len(raw)
            if digest(raw) != entry.sha256:
                return {**result, "reason": f"Recovered payload {sequence} failed its digest check."}
            update = json.loads(raw)
            if (update["sequence"], impact(update["before"]), impact(update["after"])) != (
                sequence, entry.before, entry.after
            ):
                return {**result, "reason": f"Payload {sequence} contradicts its signed impact."}
            if sequence not in snapshot.delivered:
                result["recovered"].append(sequence)
            if entry.before and entry.before.overlaps(scope):
                prior = active.get(update["bulletin"])
                if not prior or prior["sequence"] != update["predecessor"]:
                    return {**result, "reason": f"Predecessor for payload {sequence} is unresolved."}
                del active[update["bulletin"]]
            if entry.after and entry.after.overlaps(scope):
                active[update["bulletin"]] = {
                    "id": update["bulletin"], "sequence": sequence, "hazard": update["hazard"],
                    "start": max(scope.start, entry.after.start), "end": min(scope.end, entry.after.end),
                }
        return {
            **result,
            "status": "verified_match" if active else "verified_empty",
            "alerts": list(active.values()),
            "reason": "All relevant updates through the reported cutoff were verified.",
        }

    def evaluate(self, scope):
        for attempt in range(1, 4):
            with self._lock:
                snapshot = self._state
                version = self._scope_version(snapshot, scope)
            result = self._project(snapshot, scope)
            with self._lock:
                if version == self._scope_version(self._state, scope):
                    return {**result, "attempts": attempt, "release_guard": "passed"}
        return {
            **result, "status": "unverified", "alerts": [], "attempts": 3,
            "release_guard": "withheld", "reason": "Relevant source state kept changing during release.",
        }


def manifest_bytes(cutoff, entries):
    return encode({
        "source": SOURCE,
        "epoch": 1,
        "checkpoint": 100,
        "cutoff": cutoff,
        "as_of": CUTOFF_TIME,
        "entries": [asdict(entry) for entry in entries],
    })


def impact(value):
    return Impact(**value) if value is not None else None
