"""Synthetic base CT series for the PyMedPhys gamma pair.

Weasis shows an RTDOSE (and a SEG) only as overlays on a base image series,
linked by Frame of Reference UID + image plane geometry (see the DICOM RT
tutorial on weasis.org). The shipped gamma pair has two RTDOSE and no CT, so
the study opens but the dose/SEG "images" do not load. This script emits a
synthetic planning-CT series on the reference dose grid's Frame of Reference
and geometry, so the dose and SEG overlay correctly. The images are synthetic
and labelled as such.

Usage:
    python make_base.py --ref <prepared_reference_rtdose> --out <out_dir>
"""

import argparse
import pathlib

import numpy as np
import pydicom
from pydicom.dataset import Dataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

CT_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.2"   # CT Image Storage


def _plane_normal(iop):
    row = np.array([float(v) for v in iop[:3]])
    col = np.array([float(v) for v in iop[3:]])
    return np.cross(row, col)


def build_ct_slice(ref_ds, series_uid, iop, normal, step, offset,
                   instance_number, pixels):
    """One classic single-frame CT slice on the reference dose grid."""
    ds = Dataset()
    ds.SOPClassUID = CT_SOP_CLASS
    ds.SOPInstanceUID = generate_uid()
    ds.Modality = "CT"
    ds.Manufacturer = "PyMedPhys demo"
    ds.SeriesDescription = "Synthetic base (dose-grid geometry)"
    ds.InstanceNumber = instance_number
    ds.SeriesNumber = 1
    ds.StudyInstanceUID = ref_ds.StudyInstanceUID
    ds.SeriesInstanceUID = series_uid
    ds.FrameOfReferenceUID = ref_ds.FrameOfReferenceUID

    # Patient fields from the reference (Type 2 where empty).
    ds.PatientName = ref_ds.PatientName
    ds.PatientID = ref_ds.PatientID
    ds.PatientBirthDate = getattr(ref_ds, "PatientBirthDate", "")
    ds.PatientSex = getattr(ref_ds, "PatientSex", "")

    # Position of this slice: reference plane + GFO[k] along the plane
    # normal (row x column).
    ipp = np.array([float(v) for v in ref_ds.ImagePositionPatient])
    position = ipp + normal * offset

    ds.ImageOrientationPatient = [float(v) for v in iop]
    ds.PixelSpacing = [float(v) for v in ref_ds.PixelSpacing]
    ds.SliceThickness = step
    ds.SliceLocation = float(np.dot(position, normal))
    ds.ImagePositionPatient = [float(v) for v in position]

    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.Rows = int(ref_ds.Rows)
    ds.Columns = int(ref_ds.Columns)
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 1

    ds.PixelData = pixels.tobytes()
    ds["PixelData"].VR = "OW"

    ds.file_meta = Dataset()
    ds.file_meta.MediaStorageSOPClassUID = CT_SOP_CLASS
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta.ImplementationClassUID = "1.2.826.0.1.3680043.8.498.1"
    ds.file_meta.ImplementationVersionName = "PYMGAMMA_DEMO_01"
    return ds


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--ref",
        required=True,
        type=pathlib.Path,
        help="prepared reference RTDOSE (original_dose_beam_4.dcm)",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=pathlib.Path,
        help="directory to write the 152 base CT slices",
    )
    args = parser.parse_args(argv)

    ref_ds = pydicom.dcmread(args.ref)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    rows = int(ref_ds.Rows)
    cols = int(ref_ds.Columns)
    spacing = [float(v) for v in ref_ds.PixelSpacing]
    iop = [float(v) for v in ref_ds.ImageOrientationPatient]
    offsets = [float(v) for v in ref_ds.GridFrameOffsetVector]
    normal = _plane_normal(iop)

    # GFO step: the axial spacing between consecutive dose planes (2.0 mm).
    step = offsets[1] - offsets[0] if len(offsets) > 1 else 0.0

    # A cylinder whose in-plane distance from the grid centre is under 60 mm:
    # 1000 (HU-ish) inside, 0 outside. The axis runs along the slice normal,
    # so the same disc repeats on every slice.
    centre_row = (rows - 1) / 2.0
    centre_col = (cols - 1) / 2.0
    row_idx = np.arange(rows)[:, None]
    col_idx = np.arange(cols)[None, :]
    dx = (col_idx - centre_col) * spacing[0]
    dy = (row_idx - centre_row) * spacing[1]
    in_plane = np.sqrt(dx * dx + dy * dy)
    pixels = np.where(in_plane < 60.0, 1000, 0).astype("<i2")

    series_uid = generate_uid(entropy_srcs=["clarus-gamma-demo-base-ct"])

    for k, offset in enumerate(offsets):
        ds = build_ct_slice(ref_ds, series_uid, iop, normal, step, offset,
                            k + 1, pixels)
        ds.save_as(out / f"base_ct_{k + 1:03d}.dcm", enforce_file_format=True)

    print(f"{len(offsets)} slices series {series_uid} -> {out}")


if __name__ == "__main__":
    main()
