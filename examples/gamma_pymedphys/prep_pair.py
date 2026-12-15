"""Prepare the PyMedPhys gamma pair for STOW.

The two shipped files carry no StudyInstanceUID/SeriesInstanceUID and
PatientName/PatientID = Anonymous; a PACS needs a study to hang them on.
Nothing else is touched: SOP Instance UIDs, dose grid, scaling, RT Plan
references stay byte-for-byte as published by PyMedPhys.

Usage:
    python prep_pair.py --src <pymedphys_data_path> --out <study_dir>
"""

import argparse
import pathlib

import pydicom
from pydicom.uid import generate_uid


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--src",
        required=True,
        type=pathlib.Path,
        help="directory holding original_dose_beam_4.dcm and logfile_dose_beam_4.dcm",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=pathlib.Path,
        help="directory to write the study (created if needed)",
    )
    args = parser.parse_args(argv)

    src = args.src
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    study = generate_uid(entropy_srcs=["clarus-gamma-demo-study"])
    series = {
        "original_dose_beam_4.dcm": generate_uid(entropy_srcs=["clarus-gamma-demo-ref"]),
        "logfile_dose_beam_4.dcm": generate_uid(entropy_srcs=["clarus-gamma-demo-eval"]),
    }
    desc = {
        "original_dose_beam_4.dcm": "Gamma reference (original plan, beam 4)",
        "logfile_dose_beam_4.dcm": "Gamma evaluation (logfile reconstructed, beam 4)",
    }

    for name, series_uid in series.items():
        ds = pydicom.dcmread(src / name)
        ds.StudyInstanceUID = study
        ds.SeriesInstanceUID = series_uid
        ds.PatientName = "PyMedPhys^Gamma"
        ds.PatientID = "PYMEDPHYS-GAMMA"
        ds.StudyDescription = "PyMedPhys gamma demo"
        ds.SeriesDescription = desc[name]
        ds.AccessionNumber = ""
        target = out / name
        ds.save_as(target, enforce_file_format=True)
        print(
            name, "study", ds.StudyInstanceUID, "series", ds.SeriesInstanceUID,
            "sop", ds.SOPInstanceUID, "bytes", target.stat().st_size,
        )

    print("STUDY", study)
    (out / "study_uid.txt").write_text(study + "\n")


if __name__ == "__main__":
    main()
