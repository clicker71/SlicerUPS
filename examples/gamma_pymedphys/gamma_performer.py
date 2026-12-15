"""UPS-RS performer for the PyMedPhys gamma demo.

A station script: it finds its own work, does it, and reports back through
UPS-RS only. It does not know the study UID in advance - it learns the two
input instances and the gamma criteria FROM the workitem (Input Information
Sequence 0040,4021 and Scheduled Processing Parameters 0074,1210), fetches
both RTDOSE over WADO-RS, runs PyMedPhys's gamma (lazy import), STOWs the
Enhanced SR + SEG, and completes the workitem.

Usage:
    python gamma_performer.py --root http://host:8024/dicomweb \
        --station GAMMA --once
"""

import argparse
import io
import logging
import sys
import tempfile
import time
import uuid
from pathlib import Path

# Allow running the script directly from a source checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from slicer_ups_client import DicomwebClient, DicomwebError, UPSClient
from slicer_ups_client.models import (
    CODE_VALUE,
    FAILED_SOP_SEQUENCE,
    FAILURE_REASON,
    INPUT_INFORMATION_SEQUENCE,
    OUTPUT_INFORMATION_SEQUENCE,
    PERFORMED_PROCEDURE_SEQUENCE,
    REFERENCED_SOP_CLASS_UID,
    REFERENCED_SOP_INSTANCE_UID,
    REFERENCED_SOP_SEQUENCE,
    SCHEDULED_STATION_NAME_CODE_SEQUENCE,
    SERIES_INSTANCE_UID,
    SOP_INSTANCE_UID,
    STATE_CANCELED,
    STATE_COMPLETED,
    STATE_SCHEDULED,
    STUDY_INSTANCE_UID,
    TYPE_OF_INSTANCES,
    get_first_item,
    get_string,
)

log = logging.getLogger("gamma_performer")

# Non-standard transitional state: PS3.4 CC.2.1 defines SCHEDULED, IN
# PROGRESS, COMPLETED and CANCELED only. A conformant origin refuses FAILED,
# which is why _fail falls back to CANCELED.
STATE_FAILED = "FAILED"

POLL_SECONDS = 5.0


def _search_scheduled(client: UPSClient, station: str) -> list:
    """Workitems in SCHEDULED state for this station, by the two keys Clarus
    accepts (keyword spelling, see the origin's conformance statement):
    Procedure Step State (0074,1000) and Scheduled Station Name Code Value
    (0040,4025 > 0008,0100).
    """
    return client.search(
        {
            "ProcedureStepState": STATE_SCHEDULED,
            "ScheduledStationNameCodeSequence.CodeValue": station,
        }
    )


def _station_of(item) -> str | None:
    seq_item = get_first_item(item.raw, SCHEDULED_STATION_NAME_CODE_SEQUENCE)
    if seq_item is None:
        return None
    return get_string(seq_item, CODE_VALUE)


def _study_uid(raw: dict) -> str:
    input_item = get_first_item(raw, INPUT_INFORMATION_SEQUENCE) or {}
    study = get_string(input_item, STUDY_INSTANCE_UID)
    if not study:
        raise RuntimeError("workitem carries no Study Instance UID")
    return study


def _input_instances(raw: dict) -> list[tuple[str, str]]:
    """The (SOP Class, SOP Instance) pairs from Input Information Sequence
    (0040,4021) > Referenced SOP Sequence (0008,1199), in requester order:
    reference first, evaluation second.
    """
    input_item = get_first_item(raw, INPUT_INFORMATION_SEQUENCE) or {}
    ref_seq = input_item.get(REFERENCED_SOP_SEQUENCE, {})
    items = ref_seq.get("Value", []) if isinstance(ref_seq, dict) else []
    pairs: list[tuple[str, str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sop_class = get_string(it, REFERENCED_SOP_CLASS_UID)
        sop_instance = get_string(it, REFERENCED_SOP_INSTANCE_UID)
        if sop_class and sop_instance:
            pairs.append((sop_class, sop_instance))
    return pairs


def _fmt_param_value(param) -> str:
    """The log spelling of one parameter value (CODE as scheme:value)."""
    if param.value is None:
        return "(none)"
    if param.value_type == "CODE":
        code = param.value
        if not code.value:
            return "(none)"
        return f"{code.scheme}:{code.value}" if code.scheme else code.value
    text = str(param.value)
    return text if text else "(none)"


def _dicom_part(content_type: str | None, body: bytes) -> bytes:
    """The DICOM bytes of a WADO-RS instance response (multipart or bare)."""
    if not content_type or not content_type.lower().startswith("multipart"):
        return body
    boundary = None
    for piece in content_type.split(";"):
        piece = piece.strip()
        if piece.lower().startswith("boundary="):
            boundary = piece.split("=", 1)[1].strip().strip('"').strip("'")
            break
    if not boundary:
        return body
    delimiter = ("--" + boundary).encode("utf-8")
    start = body.find(delimiter)
    if start == -1:
        return body
    header_end = body.find(b"\r\n\r\n", start)
    if header_end == -1:
        return body
    payload_start = header_end + 4
    end = body.find(b"\r\n" + delimiter, payload_start)
    if end == -1:
        return body[payload_start:]
    return body[payload_start:end]


def _series_for_instance(web: DicomwebClient, study: str, instance: str) -> str:
    """Find the series that owns one instance (QIDO-RS on the study's
    instances, SOPInstanceUID key), so WADO-RS can address it.
    """
    rows = web.get(
        f"/studies/{study}/instances", params={"SOPInstanceUID": instance}
    )
    if rows is None:
        return None
    if isinstance(rows, dict):
        rows = [rows]
    for row in rows:
        if get_string(row, SOP_INSTANCE_UID) == instance:
            series = get_string(row, SERIES_INSTANCE_UID)
            if series:
                return series
    return None


def _fetch_instance(web: DicomwebClient, study: str, series: str, instance: str) -> bytes:
    response = web.request(
        "GET",
        f"/studies/{study}/series/{series}/instances/{instance}",
        raw=True,
        accept='multipart/related; type="application/dicom"',
    )
    content_type = response.headers.get("Content-Type", "") if response.headers else ""
    return _dicom_part(content_type, response.content)


def _stow(web: DicomwebClient, instances: list[tuple[str, bytes]]) -> tuple[set[str], dict[str, str]]:
    """STOW-RS (PS3.18 10.5): POST /studies, multipart/related type=application/dicom.

    Returns `(stored, failed)` from the application/dicom+json response: the
    set of SOP Instance UIDs the origin reports in Referenced SOP Sequence
    (0008,1199), and a map of each refused SOP Instance UID (0008,1155) in the
    Failed SOP Sequence (0008,1198) to its Failure Reason (0008,1197). A 200
    response whose body cannot be parsed yields an empty `stored` set - the
    caller must not treat an unverifiable outcome as success.
    """
    import requests

    boundary = "slicerups-gamma-" + uuid.uuid4().hex
    chunks = []
    for _name, data in instances:
        chunks.append(
            f"--{boundary}\r\nContent-Type: application/dicom\r\n\r\n".encode("ascii")
            + data
            + b"\r\n"
        )
    body = b"".join(chunks) + f"--{boundary}--\r\n".encode("ascii")
    headers = {
        "Content-Type": f'multipart/related; type="application/dicom"; boundary={boundary}',
        "Accept": "application/dicom+json",
    }
    if web.token:
        headers["Authorization"] = f"Bearer {web.token}"
    response = requests.post(
        f"{web.root_url}/studies",
        data=body,
        headers=headers,
        timeout=web.timeout,
    )
    if response.status_code >= 400:
        raise DicomwebError(response.status_code, response.reason, response.content)

    stored: set[str] = set()
    failed: dict[str, str] = {}
    payload = response.json()
    datasets = payload if isinstance(payload, list) else [payload]
    for ds in datasets:
        if not isinstance(ds, dict):
            continue
        ref_seq = ds.get(REFERENCED_SOP_SEQUENCE, {})
        for it in ref_seq.get("Value", []) if isinstance(ref_seq, dict) else []:
            uid = get_string(it, REFERENCED_SOP_INSTANCE_UID) if isinstance(it, dict) else None
            if uid:
                stored.add(uid)
        failed_seq = ds.get(FAILED_SOP_SEQUENCE, {})
        for it in failed_seq.get("Value", []) if isinstance(failed_seq, dict) else []:
            if not isinstance(it, dict):
                continue
            uid = get_string(it, REFERENCED_SOP_INSTANCE_UID)
            if uid:
                failed[uid] = get_string(it, FAILURE_REASON) or "unspecified failure"
    return stored, failed


def _output_item(study: str, series: str, sop_class: str, sop_instance: str) -> dict:
    return {
        STUDY_INSTANCE_UID: {"vr": "UI", "Value": [study]},
        SERIES_INSTANCE_UID: {"vr": "UI", "Value": [series]},
        # Type of Instances (0040,E020) is Type 1 in the Referenced Instances
        # and Access Macro (PS3.3 Table 10-3b), mirroring the input sequence.
        TYPE_OF_INSTANCES: {"vr": "CS", "Value": ["DICOM"]},
        REFERENCED_SOP_SEQUENCE: {
            "vr": "SQ",
            "Value": [
                {
                    REFERENCED_SOP_CLASS_UID: {"vr": "UI", "Value": [sop_class]},
                    REFERENCED_SOP_INSTANCE_UID: {"vr": "UI", "Value": [sop_instance]},
                }
            ],
        },
    }


def _output_patch(study: str, sr, seg) -> dict:
    """The performer report (0074,1216) > Output Information Sequence
    (0040,4033), mirroring how _build_workitem nests the input references.
    """
    return {
        PERFORMED_PROCEDURE_SEQUENCE: {
            "vr": "SQ",
            "Value": [
                {
                    OUTPUT_INFORMATION_SEQUENCE: {
                        "vr": "SQ",
                        "Value": [
                            _output_item(
                                study, sr.SeriesInstanceUID, sr.SOPClassUID, sr.SOPInstanceUID
                            ),
                            _output_item(
                                study, seg.SeriesInstanceUID, seg.SOPClassUID, seg.SOPInstanceUID
                            ),
                        ],
                    }
                }
            ],
        }
    }


def _run_one(client: UPSClient, web: DicomwebClient, uid: str, out_dir: Path) -> None:
    claimed = False
    try:
        item = client.claim(uid)
        claimed = True
        print(f"claim {uid}")

        study = _study_uid(item.raw)
        pairs = _input_instances(item.raw)
        if len(pairs) != 2:
            raise RuntimeError(
                f"workitem {uid} names {len(pairs)} input instances; "
                "gamma needs exactly 2 (reference, evaluation)"
            )
        ref_cls, ref_inst = pairs[0]
        eval_cls, eval_inst = pairs[1]

        params = {p.concept_name.value: p for p in item.parameters}

        print(f"workitem: uid={uid} station={_station_of(item) or '(none)'}")
        for cls, inst in pairs:
            print(f"input instance: {cls} {inst}")
        if item.parameters:
            for param in item.parameters:
                print(
                    f"parameter: {param.concept_name.value} ({param.value_type}) = "
                    f"{_fmt_param_value(param)}"
                )
        else:
            print("parameter: (none)")

        dose_pct = float(params["DOSE_PCT"].value) if "DOSE_PCT" in params else 0.5
        dist_mm = float(params["DIST_MM"].value) if "DIST_MM" in params else 0.5
        low_cutoff = float(params["LOW_CUTOFF"].value) if "LOW_CUTOFF" in params else 20.0
        local_param = params.get("LOCAL_GAMMA")
        local_gamma = str(local_param.value).strip() != "0" if local_param else True

        ref_param = params.get("REF_SOP_UID")
        if ref_param is not None and str(ref_param.value) != ref_inst:
            raise RuntimeError(
                f"REF_SOP_UID {ref_param.value!r} does not match the reference instance {ref_inst}"
            )
        eval_param = params.get("EVAL_SOP_UID")
        if eval_param is not None and str(eval_param.value) != eval_inst:
            raise RuntimeError(
                f"EVAL_SOP_UID {eval_param.value!r} does not match the evaluation instance {eval_inst}"
            )

        ref_series = _series_for_instance(web, study, ref_inst)
        if not ref_series:
            raise RuntimeError(f"reference instance {ref_inst} not found in study {study}")
        eval_series = _series_for_instance(web, study, eval_inst)
        if not eval_series:
            raise RuntimeError(f"evaluation instance {eval_inst} not found in study {study}")

        ref_bytes = _fetch_instance(web, study, ref_series, ref_inst)
        eval_bytes = _fetch_instance(web, study, eval_series, eval_inst)
        (out_dir / f"{ref_inst}.dcm").write_bytes(ref_bytes)
        (out_dir / f"{eval_inst}.dcm").write_bytes(eval_bytes)
        print(f"fetch ref={ref_inst} eval={eval_inst}")

        # Lazy imports: this folder imports without pymedphys/numpy/pydicom.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import pydicom
        import emit_gamma

        ref_ds = pydicom.dcmread(io.BytesIO(ref_bytes))
        eval_ds = pydicom.dcmread(io.BytesIO(eval_bytes))
        result = emit_gamma.run_gamma(
            ref_ds, eval_ds, dose_pct, dist_mm, low_cutoff, local_gamma,
        )
        numbers = result["numbers"]
        print(
            f"gamma pass={numbers['pass_rate']}% analysed={numbers['analysed']} "
            f"failing={numbers['failing']} mean={numbers['mean']} max={numbers['max']}"
        )

        sr = emit_gamma.build_sr(ref_ds, eval_ds, numbers, dose_pct, dist_mm, low_cutoff)
        seg = emit_gamma.build_seg(ref_ds, result["mask"], result["description"])

        sr_buf = io.BytesIO()
        sr.save_as(sr_buf, enforce_file_format=True)
        seg_buf = io.BytesIO()
        seg.save_as(seg_buf, enforce_file_format=True)
        stored, failed = _stow(
            web,
            [("sr_gamma.dcm", sr_buf.getvalue()), ("seg_gamma.dcm", seg_buf.getvalue())],
        )
        print(f"stow sr={sr.SOPInstanceUID} seg={seg.SOPInstanceUID}")

        for refused_uid, reason in failed.items():
            log.warning("STOW refused instance %s: %s", refused_uid, reason)
        if not (sr.SOPInstanceUID in stored and seg.SOPInstanceUID in stored):
            # Only a fully stored pair may complete (PS3.18 10.5: a partial
            # store still answers 200 with the refused instances in the Failed
            # SOP Sequence). Leave the workitem to the fail path rather than
            # publishing outputs for a half-written result.
            missing = [
                name
                for name, sop_uid in (("SR", sr.SOPInstanceUID), ("SEG", seg.SOPInstanceUID))
                if sop_uid not in stored
            ]
            raise RuntimeError(
                f"STOW stored {sorted(stored)} but refused {missing}: {failed or 'no reason'}"
            )

        client.update(uid, _output_patch(study, sr, seg))
        client.change_state(uid, STATE_COMPLETED)
        print(f"complete {uid}")
    except Exception as exc:
        log.exception("workitem %s failed", uid)
        _fail(client, uid, str(exc), claimed)


def _fail(client: UPSClient, uid: str, reason: str, claimed: bool) -> None:
    if not claimed:
        # The claim was refused - another performer owns the workitem - so this
        # station must not touch it further (cancel included).
        log.warning("workitem %s not claimed by this performer; leaving it alone", uid)
        return
    try:
        client.change_state(uid, STATE_FAILED)
        print(f"fail {uid}: {reason}")
    except Exception as exc:
        log.warning("FAILED state rejected for %s (%s); canceling", uid, exc)
        try:
            client.cancel(uid, reason=reason)
            print(f"cancel {uid}: {reason}")
        except Exception:
            log.exception("could not cancel %s", uid)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True, help="DICOMweb root, e.g. http://host:8024/dicomweb")
    parser.add_argument("--token", help="Bearer token (optional)")
    parser.add_argument(
        "--station", default="GAMMA",
        help="Scheduled Station Name code value this performer serves (default GAMMA)",
    )
    parser.add_argument("--ae", default="GAMMA-STATION", help="this performer's AE title")
    parser.add_argument("--out", help="temp dir for the two fetched RTDOSE (default: a new temp dir)")
    parser.add_argument("--once", action="store_true", help="exit after one workitem (default: loop)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)

    if not args.station:
        # An empty station key matches everything on a conformant origin
        # (PS3.18 8.3); refuse to run that way rather than process a foreign
        # workitem.
        raise SystemExit("--station must name the Scheduled Station Name code value")

    web = DicomwebClient(args.root, token=args.token)
    client = UPSClient(web)
    out_dir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="gamma-performer-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"station {args.station} ae {args.ae}")

    while True:
        items = _search_scheduled(client, args.station)
        for item in items:
            if item.state != STATE_SCHEDULED or _station_of(item) != args.station:
                # The origin ignored a filter and returned a workitem this
                # station must not touch; fail loudly instead of processing it.
                raise RuntimeError(
                    f"origin returned workitem {item.uid} "
                    f"(state={item.state}, station={_station_of(item)}) "
                    "outside the requested filter"
                )
            _run_one(client, web, item.uid, out_dir)
            if args.once:
                return 0
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
