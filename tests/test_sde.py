from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from eve_esi.sde import SDE_TABLES, SDEError, SDEManager

FIXTURES = Path(__file__).parent / "fixtures" / "sde"


def test_lookups(sde):
    assert sde.type_name(587) == "Rifter"
    assert sde.find_type_id("rifter") == 587
    assert sde.category_id(587) == 6
    assert sde.group_name(11371) == "Assault Frigate"
    assert {"type_id": 587, "name": "Rifter"} in sde.search_types("rift")


def test_blueprint_by_product_and_by_blueprint(sde):
    by_product = sde.get_blueprint(587)
    by_bp = sde.get_blueprint(691)
    assert by_product["blueprint_type_id"] == by_bp["blueprint_type_id"] == 691
    assert by_product["product_type_id"] == by_bp["product_type_id"] == 587
    assert by_product["activity"] == "manufacturing"
    assert sde.get_blueprint(34) is None


def test_dogma_by_name_and_full_structure_dogma(sde):
    assert sde.dogma_attr(35825, 2602) == 0.85
    assert sde.dogma_by_name(35825, "strEngTimeBonus") == 0.85
    assert sde.named_dogma(35825)["hp"] == 1000  # structures keep every attribute
    assert 587 not in sde.dogma  # other types keep only industry attributes


def test_named_keys_and_plain_names(tmp_path):
    for table in SDE_TABLES:
        shutil.copy(FIXTURES / f"{table}.jsonl", tmp_path / f"{table}.jsonl")
    (tmp_path / "types.jsonl").write_text(
        json.dumps({"typeID": 34, "groupID": 18, "name": "Tritanium"}) + "\n"
    )
    from eve_esi.sde import SDE
    s = SDE.from_directory(tmp_path)
    assert s.type_name(34) == "Tritanium"


class FakeResponse:
    def __init__(self, url: str, body: bytes = b"{}"):
        self.url = url
        self._body = body

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self._body)

    def iter_content(self, chunk_size=1):
        yield self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeSession:
    def __init__(self, release: str):
        self.release = release
        self.headers: dict = {}
        self.downloads: list[str] = []
        self.fail = False

    def get(self, url, **kwargs):
        if self.fail:
            import requests
            raise requests.ConnectionError("offline")
        if url.endswith("/latest/"):
            return FakeResponse(url.replace("latest", self.release))
        self.downloads.append(url)
        table = url.rsplit("/", 1)[-1]
        return FakeResponse(url, (FIXTURES / table).read_bytes())


def test_manager_downloads_and_skips_when_current(tmp_path):
    session = FakeSession("20261116T124006Z")
    mgr = SDEManager(cache_dir=tmp_path, base_url="https://sde.example", session=session)
    assert mgr.update() == {"updated": True, "release": "20261116T124006Z"}
    assert len(session.downloads) == len(SDE_TABLES)
    assert session.downloads[0].startswith("https://sde.example/tranquility/20261116T124006Z/")

    assert mgr.update()["updated"] is False
    assert len(session.downloads) == len(SDE_TABLES)

    session.release = "20261201T000000Z"
    assert mgr.update()["updated"] is True
    assert mgr.status()["release"] == "20261201T000000Z"
    assert mgr.get().type_name(587) == "Rifter"


def test_manager_uses_cache_when_offline(tmp_path):
    session = FakeSession("r1")
    mgr = SDEManager(cache_dir=tmp_path, session=session, check_interval=0)
    mgr.update()
    session.fail = True
    time.sleep(0.01)
    assert mgr.get().type_name(587) == "Rifter"


def test_manager_raises_when_offline_and_empty(tmp_path):
    session = FakeSession("r1")
    session.fail = True
    mgr = SDEManager(cache_dir=tmp_path, session=session)
    with pytest.raises(SDEError):
        mgr.get()


def test_manager_reports_unwritable_cache(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    mgr = SDEManager(cache_dir=locked / "sde_cache", session=FakeSession("r1"))
    try:
        if os.access(locked, os.W_OK):
            pytest.skip("running as root: permissions are not enforced")
        with pytest.raises(SDEError, match="Cannot write the SDE cache"):
            mgr.get()
    finally:
        locked.chmod(0o700)
