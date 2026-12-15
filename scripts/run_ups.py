"""CLI for the SlicerUPS core (works inside and outside 3D Slicer).

Verbs mirror the Weasis `ups:` commands and the dwv surface:

    python run_ups.py search --root http://host:8042/dicomweb --modality CT
    python run_ups.py run --root ... --study 1.2.3 --code 99CLARUS:CT-ORGAN-SEG
    python run_ups.py watch --root ... --uid <workitem-uid> [--watch-mode poll]
    python run_ups.py outputs --root ... --uid <workitem-uid> --out /tmp/results
    python run_ups.py cancel --root ... --uid <workitem-uid> --reason "..."
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from pathlib import Path

# Allow running the script directly from a source checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from slicer_ups_client import Catalog, Code, DicomwebClient, InputInstance, UPSClient, WorkitemParameter  # noqa: E402

log = logging.getLogger("slicer_ups_client")


def _client(args: argparse.Namespace) -> UPSClient:
    return UPSClient(DicomwebClient(args.root, token=args.token))


def _print_workitem(item) -> None:
    print(json.dumps({"uid": item.uid, "state": item.state}, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_ups")
    parser.add_argument("--root", required=True, help="DICOMweb root, e.g. http://host:8042/dicomweb")
    parser.add_argument("--token", help="Bearer token (optional)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="verb", required=True)

    p = sub.add_parser("search")
    p.add_argument("--modality")
    p.add_argument("--body-part", dest="body_part")

    p = sub.add_parser("run")
    p.add_argument("--study", required=True)
    p.add_argument("--code", help="value or scheme:value (required unless --catalog is given)")
    p.add_argument("--modality", default="CT")
    p.add_argument("--body-part", dest="body_part", help="body part for catalog matching")
    p.add_argument("--catalog", help="path to a catalog JSON/YAML (alternative to --code)")
    p.add_argument("--station", help="Scheduled Station Name code value (e.g. CLINFER)")
    p.add_argument(
        "--instance",
        dest="instances",
        action="append",
        metavar="SOPCLASS:SOPINSTANCE",
        help="name one input instance (repeatable); the pairs go in (0008,1199)",
    )
    p.add_argument(
        "--param",
        dest="params",
        action="append",
        metavar="CODE=TYPE=VALUE",
        help=(
            "name one workitem parameter (repeatable); TYPE is "
            "NUMERIC|TEXT|CODE|DATETIME|DATE|TIME|UIDREF|PNAME"
        ),
    )
    p.add_argument("--watch-mode", dest="watch_mode", default="auto")
    p.add_argument("--poll-interval", dest="poll_interval", type=float, default=2.0)
    p.add_argument("--timeout", type=float)

    p = sub.add_parser("watch")
    p.add_argument("--uid", required=True)
    p.add_argument("--watch-mode", dest="watch_mode", default="auto")
    p.add_argument("--poll-interval", dest="poll_interval", type=float, default=2.0)
    p.add_argument("--timeout", type=float)

    p = sub.add_parser("cancel")
    p.add_argument("--uid", required=True)
    p.add_argument("--reason")

    p = sub.add_parser("outputs")
    p.add_argument("--uid", required=True)
    p.add_argument("--out", type=Path)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    client = _client(args)

    if args.verb == "search":
        for item in client.search({"Modality": args.modality} if args.modality else {}):
            _print_workitem(item)
    elif args.verb == "run":
        code = _resolve_code(args)
        instances = _parse_instances(args.instances)
        params = _parse_params(args.params)
        _print_run_summary(args.study, code, args.station, instances, params)
        uid = client.run(
            args.study,
            code,
            modality=args.modality,
            station=args.station,
            instances=instances,
            params=params,
            watch_mode=args.watch_mode,
            poll_interval=args.poll_interval,
            timeout=args.timeout,
        )
        print(uid)
    elif args.verb == "watch":
        item = client.watch(
            args.uid,
            mode=args.watch_mode,
            poll_interval=args.poll_interval,
            timeout=args.timeout,
        )
        _print_workitem(item)
    elif args.verb == "cancel":
        client.cancel(args.uid, reason=args.reason)
    elif args.verb == "outputs":
        paths = client.download_outputs(args.uid, out_dir=args.out)
        for path in paths:
            print(path)
    return 0


def _parse_instances(values: list[str] | None) -> list[InputInstance] | None:
    if not values:
        return None
    instances: list[InputInstance] = []
    for value in values:
        sop_class, sep, sop_instance = value.partition(":")
        if not sep or not sop_class or not sop_instance:
            raise SystemExit(
                f"run --instance expects SOPCLASS:SOPINSTANCE, got {value!r}"
            )
        instances.append(
            InputInstance(sop_class_uid=sop_class, sop_instance_uid=sop_instance)
        )
    return instances


_PARAM_TYPES = ("NUMERIC", "TEXT", "CODE", "DATETIME", "DATE", "TIME", "UIDREF", "PNAME")


def _parse_params(values: list[str] | None) -> list[WorkitemParameter] | None:
    """Parse `--param CODE=TYPE=VALUE` into WorkitemParameter items.

    The concept name is a private code (scheme `99CLARUS`, PS3.3 8.2); the
    value is coerced by TYPE: NUMERIC -> float (finite only), CODE -> a Code
    with an optional `SCHEME:VALUE` spelling, everything else verbatim. A
    malformed value is a user error (exit code 2, argparse-style).
    """
    if not values:
        return None
    params: list[WorkitemParameter] = []
    for value in values:
        # Split on at most two separators: the VALUE half may itself contain
        # "=" (e.g. a TEXT or UIDREF), so only CODE and TYPE are split off.
        parts = value.split("=", 2)
        if len(parts) != 3 or not all(parts):
            print(f"run --param expects CODE=TYPE=VALUE, got {value!r}", file=sys.stderr)
            raise SystemExit(2)
        code_value, value_type, raw = parts
        value_type = value_type.strip().upper()
        if value_type not in _PARAM_TYPES:
            print(
                f"run --param TYPE must be one of {', '.join(_PARAM_TYPES)}, "
                f"got {value_type!r}",
                file=sys.stderr,
            )
            raise SystemExit(2)
        concept = Code(code_value, "99CLARUS", "")
        if value_type == "NUMERIC":
            try:
                number = float(raw)
            except ValueError:
                print(f"run --param NUMERIC value must be a number, got {raw!r}", file=sys.stderr)
                raise SystemExit(2)
            if not math.isfinite(number):
                print(f"run --param NUMERIC value must be finite, got {raw!r}", file=sys.stderr)
                raise SystemExit(2)
            value = number
        elif value_type == "CODE":
            scheme, sep, code_val = raw.partition(":")
            if sep:
                # A CODE spelled ":value" names no scheme; refuse it instead of
                # silently shipping an empty coding scheme designator.
                if not scheme:
                    print(
                        f"run --param CODE value scheme must not be empty, got {raw!r}",
                        file=sys.stderr,
                    )
                    raise SystemExit(2)
                value = Code(code_val, scheme, "")
            else:
                value = Code(raw, "99CLARUS", "")
        else:
            value = raw
        params.append(
            WorkitemParameter(concept_name=concept, value_type=value_type, value=value)
        )
    return params


def _resolve_code(args: argparse.Namespace) -> Code:
    if args.catalog:
        catalog = Catalog(Path(args.catalog))
        body_part = getattr(args, "body_part", None)
        code = catalog.match(args.modality, body_part)
        if code is None:
            qualifier = f" and body-part {body_part}" if body_part else ""
            raise SystemExit(f"no catalog entry matches modality {args.modality}{qualifier}")
        return code
    if not args.code:
        raise SystemExit("run needs --code or --catalog")
    scheme, sep, value = args.code.partition(":")
    if not sep:
        # bare --code VALUE: the private scheme defaults to 99CLARUS.
        return Code(value=args.code, scheme="99CLARUS", meaning="")
    return Code(value=value, scheme=scheme or "99CLARUS", meaning="")


def _fmt_param_value(param: WorkitemParameter) -> str:
    """The request-log spelling of one parameter value (CODE as scheme:value)."""
    if param.value is None:
        return "(none)"
    if param.value_type == "CODE":
        code = param.value
        if not code.value:
            return "(none)"
        return f"{code.scheme}:{code.value}" if code.scheme else code.value
    text = str(param.value)
    return text if text else "(none)"


def _print_run_summary(
    study: str,
    code: Code,
    station: str | None,
    instances: list[InputInstance] | None,
    params: list[WorkitemParameter] | None,
) -> None:
    """Echo the request before posting, so the demo log shows what was sent."""
    print(
        f"workitem: study={study} code={code.scheme}:{code.value} "
        f"station={station or '(none)'}"
    )
    for inst in instances or []:
        print(f"input instance: {inst.sop_class_uid} {inst.sop_instance_uid}")
    for param in params or []:
        print(
            f"parameter: {param.concept_name.value} ({param.value_type}) = "
            f"{_fmt_param_value(param)}"
        )


if __name__ == "__main__":
    raise SystemExit(main())
