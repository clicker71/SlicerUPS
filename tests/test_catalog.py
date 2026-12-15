"""Catalog matching and the CLI --catalog / --body-part resolution path."""

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from slicer_ups_client import Catalog, Code

REPO = Path(__file__).resolve().parents[1]

PROCEDURES = [
    {
        "match": {"modality": ["CT"], "body_part": "LUNG"},
        "code": {"value": "CT-ORGAN-SEG", "scheme": "99CLARUS", "meaning": "Organ segmentation"},
    },
    {
        "match": {"modality": ["CT"]},
        "code": {"value": "CT-BRAIN", "scheme": "99CLARUS", "meaning": "Brain segmentation"},
    },
    {
        "match": {"modality": ["DX", "CR"]},
        "code": {"value": "CXR-AI", "scheme": "99CLARUS", "meaning": "Chest X-ray AI"},
    },
]


@pytest.fixture
def catalog(tmp_path: Path) -> Catalog:
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"procedures": PROCEDURES}), encoding="utf-8")
    return Catalog(path)


def _load_run_ups():
    sys.path.insert(0, str(REPO))
    spec = importlib.util.spec_from_file_location("run_ups", REPO / "scripts" / "run_ups.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_match_by_modality_and_body_part(catalog: Catalog) -> None:
    assert catalog.match("CT", "LUNG") == Code("CT-ORGAN-SEG", "99CLARUS", "Organ segmentation")


def test_match_falls_back_to_body_part_less_entry(catalog: Catalog) -> None:
    assert catalog.match("CT", "HEAD") == Code("CT-BRAIN", "99CLARUS", "Brain segmentation")


def test_match_without_body_part_skips_body_part_keyed_entries(catalog: Catalog) -> None:
    # An entry that sets body_part only matches when a body part is given.
    assert catalog.match("CT") == Code("CT-BRAIN", "99CLARUS", "Brain segmentation")


def test_match_no_modality(catalog: Catalog) -> None:
    assert catalog.match("MR") is None


def test_resolve_code_with_catalog_and_body_part(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"procedures": PROCEDURES}), encoding="utf-8")
    run_ups = _load_run_ups()
    args = argparse.Namespace(catalog=str(path), modality="CT", body_part="LUNG", code=None)
    assert run_ups._resolve_code(args) == Code("CT-ORGAN-SEG", "99CLARUS", "Organ segmentation")


def test_resolve_code_with_catalog_no_body_part(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"procedures": PROCEDURES}), encoding="utf-8")
    run_ups = _load_run_ups()
    args = argparse.Namespace(catalog=str(path), modality="CT", body_part=None, code=None)
    assert run_ups._resolve_code(args) == Code("CT-BRAIN", "99CLARUS", "Brain segmentation")


def test_cli_run_catalog_body_part(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"procedures": PROCEDURES}), encoding="utf-8")
    run_ups = _load_run_ups()

    captured: dict = {}

    class FakeClient:
        def run(self, study: str, code: Code, **kwargs) -> str:
            captured["study"] = study
            captured["code"] = code
            return "1.2.3.4"

    monkeypatch.setattr(run_ups, "_client", lambda args: FakeClient())
    rc = run_ups.main(
        [
            "--root",
            "http://localhost:8024/dicomweb",
            "run",
            "--study",
            "1.2.3",
            "--catalog",
            str(path),
            "--modality",
            "CT",
            "--body-part",
            "LUNG",
        ]
    )
    assert rc == 0
    assert captured["code"] == Code("CT-ORGAN-SEG", "99CLARUS", "Organ segmentation")
    assert captured["study"] == "1.2.3"


def test_cli_run_names_instance_references(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_ups = _load_run_ups()
    captured: dict = {}

    class FakeClient:
        def run(self, study: str, code: Code, **kwargs) -> str:
            captured.update(kwargs)
            return "1.2.3.4"

    monkeypatch.setattr(run_ups, "_client", lambda args: FakeClient())
    rc = run_ups.main(
        [
            "--root",
            "http://localhost:8024/dicomweb",
            "run",
            "--study",
            "1.2.3",
            "--code",
            "99PYMED:GAMMA",
            "--modality",
            "RTDOSE",
            "--instance",
            "1.2.840.10008.5.1.4.1.1.481.2:1.2.3.4.1",
            "--instance",
            "1.2.840.10008.5.1.4.1.1.481.2:1.2.3.4.2",
        ]
    )
    assert rc == 0
    assert [i.sop_instance_uid for i in captured["instances"]] == ["1.2.3.4.1", "1.2.3.4.2"]


def test_cli_run_param_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_ups = _load_run_ups()
    captured: dict = {}

    class FakeClient:
        def run(self, study: str, code: Code, **kwargs) -> str:
            captured.update(kwargs)
            return "1.2.3.4"

    monkeypatch.setattr(run_ups, "_client", lambda args: FakeClient())
    rc = run_ups.main(
        [
            "--root",
            "http://localhost:8024/dicomweb",
            "run",
            "--study",
            "1.2.3",
            "--code",
            "99PYMED:GAMMA",
            "--param",
            "REF_SOP_UID=UIDREF=1.2.3.4.1",
            "--param",
            "DOSE_PCT=NUMERIC=0.5",
            "--param",
            "FINDING=CODE=DCM:GAMMA",
        ]
    )
    assert rc == 0
    params = captured["params"]
    assert params is not None
    assert [p.concept_name.value for p in params] == ["REF_SOP_UID", "DOSE_PCT", "FINDING"]
    assert all(p.concept_name.scheme == "99CLARUS" for p in params)
    assert [p.value_type for p in params] == ["UIDREF", "NUMERIC", "CODE"]
    assert params[0].value == "1.2.3.4.1"
    assert params[1].value == 0.5
    assert params[2].value == Code("GAMMA", "DCM", "")

    out = capsys.readouterr().out
    assert "parameter: DOSE_PCT (NUMERIC) = 0.5" in out
    assert "parameter: REF_SOP_UID (UIDREF) = 1.2.3.4.1" in out


def test_resolve_code_scheme_value() -> None:
    run_ups = _load_run_ups()
    args = argparse.Namespace(catalog=None, modality="CT", body_part=None, code="99CLARUS:GAMMA")
    assert run_ups._resolve_code(args) == Code("GAMMA", "99CLARUS")


def test_resolve_code_bare_value_defaults_scheme() -> None:
    run_ups = _load_run_ups()
    args = argparse.Namespace(catalog=None, modality="CT", body_part=None, code="GAMMA")
    assert run_ups._resolve_code(args) == Code("GAMMA", "99CLARUS")


def test_cli_run_param_value_with_equals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_ups = _load_run_ups()
    captured: dict = {}

    class FakeClient:
        def run(self, study: str, code: Code, **kwargs) -> str:
            captured.update(kwargs)
            return "1.2.3.4"

    monkeypatch.setattr(run_ups, "_client", lambda args: FakeClient())
    rc = run_ups.main(
        [
            "--root",
            "http://localhost:8024/dicomweb",
            "run",
            "--study",
            "1.2.3",
            "--code",
            "99CLARUS:GAMMA",
            "--param",
            "NOTE=TEXT=a=b",
        ]
    )
    assert rc == 0
    params = captured["params"]
    assert params is not None and len(params) == 1
    assert params[0].concept_name.value == "NOTE"
    assert params[0].value_type == "TEXT"
    assert params[0].value == "a=b"


def test_cli_run_param_code_empty_scheme_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    run_ups = _load_run_ups()

    class FakeClient:
        def run(self, study: str, code: Code, **kwargs) -> str:
            return "1.2.3.4"

    monkeypatch.setattr(run_ups, "_client", lambda args: FakeClient())
    with pytest.raises(SystemExit) as exc_info:
        run_ups.main(
            [
                "--root",
                "http://localhost:8024/dicomweb",
                "run",
                "--study",
                "1.2.3",
                "--code",
                "99CLARUS:GAMMA",
                "--param",
                "FINDING=CODE=:GAMMA",
            ]
        )
    assert exc_info.value.code == 2
