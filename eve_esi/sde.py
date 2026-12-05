"""Local cache of CCP's Static Data Export (SDE), used for industry calculations.

The SDE is public data published by CCP. This module downloads only the
tables needed for industry (blueprints, types, groups, categories, typeDogma)
as JSON Lines, keeps them in a local cache directory, and checks for a new
release at most once per ``check_interval`` seconds.

Source layout (https://developers.eveonline.com/docs/services/static-data/):
    <base>/tranquility/latest/                -> redirects to the current release
    <base>/tranquility/<release>/<table>.jsonl -> one record per line

Records are keyed either by ``_key`` or by a named key (``typeID``,
``groupID``...); both forms are accepted. Localised strings may be a plain
string or a ``{"en": ...}`` dict.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

import requests

SDE_BASE_URL = os.environ.get("EVE_SDE_BASE_URL", "https://sde.evetech.net")
DEFAULT_CACHE_DIR = os.environ.get("EVE_SDE_DIR", "sde_cache")
SDE_TABLES = ["blueprints", "types", "groups", "categories", "typeDogma", "dogmaAttributes"]
DEFAULT_CHECK_INTERVAL = 24 * 3600

# Dogma attributes kept in memory (all others in typeDogma are discarded).
# Engineering rigs and structure hull bonuses used by industry calcs.
INDUSTRY_DOGMA_ATTRIBUTES = {
    2355,  # hiSecModifier  (rig bonus multiplier in high-sec)
    2356,  # lowSecModifier
    2357,  # nullSecModifier (also wormhole space)
    2593,  # attributeEngRigTimeBonus (e.g. -20.0 = 20% faster)
    2594,  # attributeEngRigMatBonus  (e.g. -2.0  = 2% less material)
    2595,  # attributeEngRigCostBonus
    2600,  # strEngMatBonus  (hull multiplier, e.g. 0.99)
    2601,  # strEngCostBonus (hull multiplier, e.g. 0.97)
    2602,  # strEngTimeBonus (hull multiplier, e.g. 0.85)
}

# All dogma attributes are kept for these categories (structures and their rigs),
# so bonuses can be looked up by attribute name and inspected.
FULL_DOGMA_CATEGORIES = {65, 66}  # Structure, Structure Module

_KEY_FIELDS = ("_key", "typeID", "blueprintTypeID", "groupID", "categoryID", "attributeID", "id")


class SDEError(Exception):
    """SDE download or lookup error."""


def _record_key(record: dict[str, Any]) -> int:
    for key in _KEY_FIELDS:
        if key in record:
            return int(record[key])
    raise SDEError(f"SDE record without a key: {list(record)[:5]}")


def _localized(value: Any, lang: str = "en") -> Optional[str]:
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, dict):
        return value.get(lang) or next(iter(value.values()), None)
    return str(value)


def _iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


@dataclass
class TypeInfo:
    type_id: int
    name: str
    group_id: Optional[int]
    published: bool = True
    meta_group_id: Optional[int] = None
    volume: Optional[float] = None


@dataclass
class SDE:
    """In-memory index of the SDE tables needed for industry."""

    types: dict[int, TypeInfo] = field(default_factory=dict)
    groups: dict[int, dict[str, Any]] = field(default_factory=dict)
    categories: dict[int, str] = field(default_factory=dict)
    blueprints: dict[int, dict[str, Any]] = field(default_factory=dict)
    # blueprint type_id -> maxProductionLimit (most runs per job / per copy)
    max_runs: dict[int, int] = field(default_factory=dict)
    dogma: dict[int, dict[int, float]] = field(default_factory=dict)
    # attribute id -> internal name (e.g. 2594 -> "attributeEngRigMatBonus")
    attribute_names: dict[int, str] = field(default_factory=dict)
    _attribute_ids: dict[str, int] = field(default_factory=dict, repr=False)
    release: Optional[str] = None
    # product type_id -> (blueprint type_id, activity)
    _producers: dict[int, tuple[int, str]] = field(default_factory=dict, repr=False)
    _names: dict[str, int] = field(default_factory=dict, repr=False)

    @classmethod
    def from_directory(cls, directory: Path | str, release: Optional[str] = None) -> "SDE":
        d = Path(directory)
        sde = cls(release=release)

        for rec in _iter_jsonl(d / "types.jsonl"):
            tid = _record_key(rec)
            sde.types[tid] = TypeInfo(
                type_id=tid,
                name=_localized(rec.get("name")) or str(tid),
                group_id=rec.get("groupID"),
                published=bool(rec.get("published", True)),
                meta_group_id=rec.get("metaGroupID"),
                volume=rec.get("volume"),
            )
        for rec in _iter_jsonl(d / "groups.jsonl"):
            sde.groups[_record_key(rec)] = {
                "name": _localized(rec.get("name")),
                "category_id": rec.get("categoryID"),
            }
        for rec in _iter_jsonl(d / "categories.jsonl"):
            sde.categories[_record_key(rec)] = _localized(rec.get("name")) or ""
        for rec in _iter_jsonl(d / "blueprints.jsonl"):
            sde.blueprints[_record_key(rec)] = rec.get("activities", {})
            if rec.get("maxProductionLimit"):
                sde.max_runs[_record_key(rec)] = int(rec["maxProductionLimit"])
        attrs_path = d / "dogmaAttributes.jsonl"
        if attrs_path.exists():
            for rec in _iter_jsonl(attrs_path):
                name = rec.get("name")
                if isinstance(name, dict):
                    name = _localized(name)
                if name:
                    sde.attribute_names[_record_key(rec)] = str(name)
        dogma_path = d / "typeDogma.jsonl"
        if dogma_path.exists():
            for rec in _iter_jsonl(dogma_path):
                tid = _record_key(rec)
                keep_all = sde.category_id(tid) in FULL_DOGMA_CATEGORIES
                attrs = {
                    int(a["attributeID"]): float(a["value"])
                    for a in rec.get("dogmaAttributes", [])
                    if keep_all or int(a["attributeID"]) in INDUSTRY_DOGMA_ATTRIBUTES
                }
                if attrs:
                    sde.dogma[tid] = attrs

        sde._build_indexes()
        return sde

    def _build_indexes(self) -> None:
        self._attribute_ids = {n.lower(): i for i, n in self.attribute_names.items()}
        for bp_id, activities in self.blueprints.items():
            for activity in ("manufacturing", "reaction"):
                for product in activities.get(activity, {}).get("products", []):
                    self._producers.setdefault(int(product["typeID"]), (bp_id, activity))
        for tid, t in self.types.items():
            if t.published:
                self._names.setdefault(t.name.lower(), tid)
        for tid, t in self.types.items():
            self._names.setdefault(t.name.lower(), tid)

    # ── lookups ──────────────────────────────────

    def type_name(self, type_id: int) -> str:
        t = self.types.get(type_id)
        return t.name if t else str(type_id)

    def group_id(self, type_id: int) -> Optional[int]:
        t = self.types.get(type_id)
        return t.group_id if t else None

    def category_id(self, type_id: int) -> Optional[int]:
        gid = self.group_id(type_id)
        if gid is None:
            return None
        return self.groups.get(gid, {}).get("category_id")

    def group_name(self, type_id: int) -> Optional[str]:
        gid = self.group_id(type_id)
        return self.groups.get(gid, {}).get("name") if gid is not None else None

    def find_type_id(self, name: str) -> Optional[int]:
        return self._names.get(name.strip().lower())

    def search_types(self, text: str, limit: int = 20) -> list[dict[str, Any]]:
        needle = text.strip().lower()
        out = []
        for t in self.types.values():
            if t.published and needle in t.name.lower():
                out.append({"type_id": t.type_id, "name": t.name})
                if len(out) >= limit:
                    break
        return out

    def get_blueprint(self, type_id: int) -> Optional[dict[str, Any]]:
        """Return blueprint activities for a blueprint type_id or a product type_id.

        Result: {"blueprint_type_id", "product_type_id", "activity",
                 "activities": {...raw SDE activities...}}
        """
        if type_id in self.blueprints:
            acts = self.blueprints[type_id]
            for activity in ("manufacturing", "reaction"):
                products = acts.get(activity, {}).get("products", [])
                if products:
                    return {
                        "blueprint_type_id": type_id,
                        "product_type_id": int(products[0]["typeID"]),
                        "activity": activity,
                        "activities": acts,
                    }
            return {"blueprint_type_id": type_id, "product_type_id": None,
                    "activity": None, "activities": acts}
        if type_id in self._producers:
            bp_id, activity = self._producers[type_id]
            return {
                "blueprint_type_id": bp_id,
                "product_type_id": type_id,
                "activity": activity,
                "activities": self.blueprints[bp_id],
            }
        return None

    def dogma_attr(self, type_id: int, attribute_id: int) -> Optional[float]:
        return self.dogma.get(type_id, {}).get(attribute_id)

    def attribute_id(self, name: str) -> Optional[int]:
        return self._attribute_ids.get(name.lower())

    def dogma_by_name(self, type_id: int, name: str, fallback_id: Optional[int] = None) -> Optional[float]:
        """Dogma attribute value looked up by attribute name (falls back to an ID)."""
        attr_id = self.attribute_id(name)
        if attr_id is not None:
            value = self.dogma_attr(type_id, attr_id)
            if value is not None:
                return value
        return self.dogma_attr(type_id, fallback_id) if fallback_id is not None else None

    def named_dogma(self, type_id: int) -> dict[str, float]:
        """All kept dogma attributes of a type, keyed by attribute name."""
        return {self.attribute_names.get(a, str(a)): v for a, v in self.dogma.get(type_id, {}).items()}


class SDEManager:
    """Downloads, caches and auto-updates the SDE tables."""

    def __init__(
        self,
        cache_dir: Path | str = DEFAULT_CACHE_DIR,
        base_url: str = SDE_BASE_URL,
        check_interval: int = DEFAULT_CHECK_INTERVAL,
        session: Optional[requests.Session] = None,
    ):
        self.cache_dir = Path(cache_dir)
        self.base_url = base_url.rstrip("/")
        self.check_interval = check_interval
        self._session = session or requests.Session()
        self._session.headers.setdefault("User-Agent", "EVE-ESI-Tool/0.1.0")
        self._sde: Optional[SDE] = None

    @property
    def _meta_path(self) -> Path:
        return self.cache_dir / "meta.json"

    def _read_meta(self) -> dict[str, Any]:
        if self._meta_path.exists():
            return json.loads(self._meta_path.read_text())
        return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._meta_path.write_text(json.dumps(meta, indent=2))

    def is_downloaded(self) -> bool:
        return all((self.cache_dir / f"{t}.jsonl").exists() for t in SDE_TABLES)

    def latest_release(self) -> str:
        """Return the identifier of the current SDE release.

        ``/tranquility/latest/`` redirects to ``/tranquility/<release>/``; the
        release id is taken from the final URL, or from the JSON body when the
        server answers directly.
        """
        url = f"{self.base_url}/tranquility/latest/"
        resp = self._session.get(url, timeout=30, allow_redirects=True)
        resp.raise_for_status()
        final = resp.url.rstrip("/").rsplit("/", 1)[-1]
        if final and final != "latest":
            return final
        try:
            body = resp.json()
        except ValueError:
            body = {}
        for key in ("release", "buildNumber", "build_number", "build"):
            if isinstance(body, dict) and body.get(key):
                return str(body[key])
        raise SDEError("Could not determine the latest SDE release")

    def _download_table(self, release: str, table: str) -> None:
        url = f"{self.base_url}/tranquility/{release}/{table}.jsonl"
        tmp = self.cache_dir / f"{table}.jsonl.part"
        with self._session.get(url, timeout=300, stream=True) as resp:
            resp.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1 << 20):
                    f.write(chunk)
        tmp.replace(self.cache_dir / f"{table}.jsonl")

    def update(self, force: bool = False) -> dict[str, Any]:
        """Download the SDE if missing or outdated. Returns status info."""
        try:
            return self._update(force)
        except PermissionError as e:
            raise SDEError(
                f"Cannot write the SDE cache in {self.cache_dir.resolve()}: {e}. "
                "Make that folder writable by the user running the server "
                "(in Docker: chown the host data folder to PUID:PGID, default 1000:1000)."
            ) from e

    def _update(self, force: bool) -> dict[str, Any]:
        meta = self._read_meta()
        release = self.latest_release()
        if not force and self.is_downloaded() and meta.get("release") == release:
            meta["checked_at"] = time.time()
            self._write_meta(meta)
            return {"updated": False, "release": release}

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        for table in SDE_TABLES:
            self._download_table(release, table)
        meta = {"release": release, "downloaded_at": time.time(), "checked_at": time.time()}
        self._write_meta(meta)
        self._sde = None
        return {"updated": True, "release": release}

    def status(self) -> dict[str, Any]:
        meta = self._read_meta()
        return {
            "cache_dir": str(self.cache_dir.resolve()),
            "downloaded": self.is_downloaded(),
            "release": meta.get("release"),
            "downloaded_at": meta.get("downloaded_at"),
            "checked_at": meta.get("checked_at"),
        }

    def get(self, auto_update: bool = True) -> SDE:
        """Return the loaded SDE, downloading/updating it when needed.

        If the update check fails but a cached copy exists, the cached copy is
        used, so the server keeps working offline.
        """
        meta = self._read_meta()
        stale = time.time() - float(meta.get("checked_at", 0)) > self.check_interval
        if auto_update and (not self.is_downloaded() or stale):
            try:
                self.update()
                meta = self._read_meta()
            except (requests.RequestException, SDEError) as e:
                if not self.is_downloaded():
                    if isinstance(e, SDEError):
                        raise
                    raise SDEError(f"SDE not available and download failed: {e}") from e
        if self._sde is None or self._sde.release != meta.get("release"):
            self._sde = SDE.from_directory(self.cache_dir, release=meta.get("release"))
        return self._sde
