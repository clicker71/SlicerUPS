"""Build the evaluation RTDOSE for the PyMedPhys gamma pair.

The public Weasis RT demo archive ships one real RTDOSE, so the demo
generates the evaluation as the same dose shifted by a few millimetres -
the classic simulated-delivery error used across gamma QA demos. A real
shift makes the penumbra fail coherently instead of scattering random
voxels over a synthetic grid.

Usage:
    python make_eval_dose.py --ref <reference_rtdose> --out <out_dir> \
        [--shift-mm X Y Z]
"""

import argparse
import pathlib

import numpy as np
import pydicom
import scipy.ndimage
from pydicom.dataset import Dataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

RTDOSE_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.481.2"  # RT Dose Storage
UINT32_MAX = 2**32 - 1


def shift_dose(ds, shift_mm):
    """Return the dose grid shifted by shift_mm, in Gy (float64).

    The pixel array is (frames, rows, cols). The requested mm vector is
    (X, Y, Z) = (row direction, column direction, slice direction): X and Y
    follow the two Image Orientation (Patient) triplets, Z the Grid Frame
    Offset Vector normal (PS3.3 C.8.8.3.2). In-plane pixel shifts are
    mm / PixelSpacing per axis and the slice shift is mm / GFO step, so the
    array-order shift vector reorders to (z, y, x).
    """
    dose = ds.pixel_array.astype(np.float64) * float(ds.DoseGridScaling)
    spacing = [float(v) for v in ds.PixelSpacing]
    offsets = [float(v) for v in ds.GridFrameOffsetVector]
    step = offsets[1] - offsets[0] if len(offsets) > 1 else 0.0
    shift_pix = (
        shift_mm[2] / step if step else 0.0,
        shift_mm[1] / spacing[1],
        shift_mm[0] / spacing[0],
    )
    return scipy.ndimage.shift(
        dose, shift_pix, order=1, mode="nearest", prefilter=False
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--ref",
        required=True,
        type=pathlib.Path,
        help="reference RTDOSE (the demo archive's RT Dose instance)",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=pathlib.Path,
        help="directory to write the evaluation RTDOSE",
    )
    parser.add_argument(
        "--shift-mm",
        nargs=3,
        type=float,
        default=[3.0, 0.0, 0.0],
        metavar=("X", "Y", "Z"),
        help="shift along row/column/slice direction, mm (default 3.0 0.0 0.0)",
    )
    args = parser.parse_args(argv)

    ref = pydicom.dcmread(args.ref)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    shifted = shift_dose(ref, args.shift_mm)
    # Back to grid units, clipped to the unsigned 32-bit pixel range the
    # header already declares (BitsAllocated/BitsStored stay untouched).
    scaled = np.clip(
        np.rint(shifted / float(ref.DoseGridScaling)), 0.0, float(UINT32_MAX)
    )
    ref.PixelData = scaled.astype("<u4").tobytes()
    ref["PixelData"].VR = "OW"

    ref.SOPInstanceUID = generate_uid(entropy_srcs=["clarus-gamma-demo-eval-sop"])
    ref.SeriesInstanceUID = generate_uid(entropy_srcs=["clarus-gamma-demo-eval-series"])
    ref.SeriesDescription = (
        "Evaluation dose (simulated %.1f/%.1f/%.1f mm shift)" % tuple(args.shift_mm)
    )
    ref.InstanceNumber = 1

    ref.file_meta = Dataset()
    ref.file_meta.MediaStorageSOPClassUID = RTDOSE_SOP_CLASS
    ref.file_meta.MediaStorageSOPInstanceUID = ref.SOPInstanceUID
    ref.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ref.file_meta.ImplementationClassUID = "1.2.826.0.1.3680043.8.498.1"
    ref.file_meta.ImplementationVersionName = "PYMGAMMA_DEMO_01"

    target = out / "eval_dose.dcm"
    ref.save_as(target, enforce_file_format=True)
    print(
        "shift %.1f/%.1f/%.1f mm  SOP %s  series %s  -> %s"
        % (
            args.shift_mm[0],
            args.shift_mm[1],
            args.shift_mm[2],
            ref.SOPInstanceUID,
            ref.SeriesInstanceUID,
            target,
        )
    )


if __name__ == "__main__":
    main()
