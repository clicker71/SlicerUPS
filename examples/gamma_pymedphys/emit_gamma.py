"""Gamma analysis on two RT Dose objects -> Enhanced SR (TID 1500) + SEG.

The gamma itself is PyMedPhys's own (`pymedphys.gamma`,
`pymedphys.dicom.zyx_and_dose_from_dataset`); the DICOM output is written
with pydicom only. No vendor code, no local ABI: this is what a site that
uses PyMedPhys can run on its own.

Usage:
    python emit_gamma.py --study-dir <study_dir> --out <out_dir> \
        [--dd 0.5] [--dta 0.5] [--local] [--cutoff 20]
"""

import argparse
import datetime
import pathlib

import numpy as np
import pydicom
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.tag import Tag
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

# --- criteria defaults ------------------------------------------------
DEFAULT_DOSE_PCT = 0.5        # dose difference criterion, %
DEFAULT_DIST_MM = 0.5         # distance-to-agreement criterion, mm
DEFAULT_LOW_CUTOFF = 20.0     # lower percent dose cutoff, %
DEFAULT_LOCAL_GAMMA = True

# --- codes --------------------------------------------------------------
DCM = "DCM"
DCMR = "DCMR"
UCUM = "UCUM"
LOCAL = "99CLARUS"

SR_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.88.22"      # Enhanced SR
SEG_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.66.4"      # Segmentation Storage

CODE_ROOT = ("126000", DCM, "Imaging Measurement Report")
CODE_MEASUREMENTS = ("126010", DCM, "Imaging Measurements")
CODE_GROUP = ("125007", DCM, "Measurement Group")
CODE_SOURCE = ("121112", DCM, "Source of Measurement")
CODE_FINDING = ("121071", DCM, "Finding")
CODE_ALGORITHM_NAME = ("111001", DCM, "Algorithm Name")
CODE_ALGORITHM_VERSION = ("111003", DCM, "Algorithm Version")
CODE_FINDING_GAMMA = ("GAMMA-ANALYSIS", LOCAL, "Gamma analysis")

FINDINGS = {
    "GAMMA-PASS-RATE": "Gamma pass rate",
    "GAMMA-POINTS": "Analysed points",
    "GAMMA-FAILS": "Failing points",
    "GAMMA-MEAN": "Mean gamma",
    "GAMMA-MAX": "Maximum gamma",
    "GAMMA-DOSE-CRIT": "Dose difference criterion",
    "GAMMA-DIST-CRIT": "Distance-to-agreement criterion",
    "GAMMA-CUTOFF": "Low dose threshold",
}


def code(value, scheme, meaning):
    item = Dataset()
    item.CodeValue = value
    item.CodingSchemeDesignator = scheme
    item.CodeMeaning = meaning
    return item


def local(value):
    return code(value, LOCAL, FINDINGS[value])


def item(value_type, relationship, concept):
    ds = Dataset()
    if relationship is not None:
        ds.RelationshipType = relationship
    ds.ValueType = value_type
    ds.ConceptNameCodeSequence = Sequence([concept])
    return ds


def num_item(concept, value, units, finding):
    ds = item("NUM", "CONTAINS", concept)
    measured = Dataset()
    measured.NumericValue = value
    measured.MeasurementUnitsCodeSequence = Sequence([code(*units)])
    ds.MeasuredValueSequence = Sequence([measured])
    mod = item("CODE", "HAS CONCEPT MOD", code(*CODE_FINDING))
    mod.ConceptCodeSequence = Sequence([code(*finding)])
    ds.ContentSequence = Sequence([mod])
    return ds


def text_item(relationship, concept, text):
    ds = item("TEXT", relationship, concept)
    ds.TextValue = text
    return ds


def image_item(source):
    ds = item("IMAGE", "CONTAINS", code(*CODE_SOURCE))
    ref = Dataset()
    ref.ReferencedSOPClassUID = source.SOPClassUID
    ref.ReferencedSOPInstanceUID = source.SOPInstanceUID
    ds.ReferencedSOPSequence = Sequence([ref])
    return ds


# One module-level Device UID per process: the SR and SEG this module emits in
# a single run describe the work of the same device.
OBSERVER_DEVICE_UID = generate_uid()


def author_observer_sequence():
    """A dataset-level DEVICE observer for the SR Document General Module.

    TID 1500 row 3 makes the observation context mandatory; PS3.3 C.17.2
    carries it in the Author Observer Sequence (0040,A078), whose items include
    the Identified Person or Device Macro (PS3.3 Table C.17-3b). A DEVICE
    entry needs Observer Type (0040,A084) = DEV plus the device identification
    attributes; the tags are written explicitly because pydicom's keyword map
    for some of them names a different (Verifying Observer) attribute.
    """
    observer = Dataset()
    observer.add_new(Tag(0x0040, 0xA084), "CS", "DEV")            # Observer Type
    observer.add_new(Tag(0x0008, 0x1010), "SH", "PyMedPhys")      # Station Name
    observer.add_new(Tag(0x0018, 0x1002), "UI", OBSERVER_DEVICE_UID)  # Device UID
    observer.add_new(Tag(0x0008, 0x0070), "LO", "PyMedPhys")      # Manufacturer
    observer.add_new(Tag(0x0008, 0x1090), "LO", "pymedphys gamma")  # Model Name
    return Sequence([observer])


def build_sr(ref_ds, eval_ds, numbers, dose_pct, dist_mm, low_cutoff):
    now = datetime.datetime.now()
    uid = generate_uid()

    ds = Dataset()
    ds.SpecificCharacterSet = "ISO_IR 192"
    ds.SOPClassUID = SR_SOP_CLASS
    ds.SOPInstanceUID = uid
    ds.StudyDate = now.strftime("%Y%m%d")
    ds.StudyTime = now.strftime("%H%M%S")
    ds.ContentDate = now.strftime("%Y%m%d")
    ds.ContentTime = now.strftime("%H%M%S")
    ds.AccessionNumber = ""
    ds.Modality = "SR"
    ds.Manufacturer = "PyMedPhys"
    ds.ReferringPhysicianName = ""
    ds.SeriesDescription = "Gamma analysis (TID 1500)"
    ds.InstanceNumber = 1
    ds.PatientName = ref_ds.PatientName
    ds.PatientID = ref_ds.PatientID
    ds.PatientBirthDate = ""
    ds.PatientSex = ""
    ds.StudyInstanceUID = ref_ds.StudyInstanceUID
    ds.SeriesInstanceUID = generate_uid()
    ds.StudyID = ""
    ds.SeriesNumber = 1
    ds.ManufacturerModelName = "pymedphys gamma"
    ds.SoftwareVersions = "0.41.0"

    # -- SR Document Content (PS3.3 C.17.3): the ROOT item is the dataset
    ds.ValueType = "CONTAINER"
    ds.ConceptNameCodeSequence = Sequence([code(*CODE_ROOT)])
    ds.ContinuityOfContent = "SEPARATE"
    template = Dataset()
    template.MappingResource = DCMR
    template.TemplateIdentifier = "1500"
    ds.ContentTemplateSequence = Sequence([template])

    # -- SR Document General (PS3.3 C.17.2)
    ds.CompletionFlag = "COMPLETE"
    ds.VerificationFlag = "UNVERIFIED"
    # TID 1500 row 3 (HAS OBS CONTEXT: TID 1001) is satisfied at the dataset
    # level so the content tree inherits it and carries no context items.
    ds.add_new(Tag(0x0040, 0xA078), "SQ", author_observer_sequence())

    # Evidence: the study, the two dose series and the two instances.
    study_item = Dataset()
    study_item.StudyInstanceUID = ref_ds.StudyInstanceUID
    series_items = []
    for src in (ref_ds, eval_ds):
        s = Dataset()
        s.SeriesInstanceUID = src.SeriesInstanceUID
        ref = Dataset()
        ref.ReferencedSOPClassUID = src.SOPClassUID
        ref.ReferencedSOPInstanceUID = src.SOPInstanceUID
        s.ReferencedSOPSequence = Sequence([ref])
        series_items.append(s)
    study_item.ReferencedSeriesSequence = Sequence(series_items)
    ds.CurrentRequestedProcedureEvidenceSequence = Sequence([study_item])

    # -- content tree ----------------------------------------------------
    measurements = item("CONTAINER", "CONTAINS", code(*CODE_MEASUREMENTS))
    measurements.ContinuityOfContent = "SEPARATE"

    algorithm = text_item(
        "HAS CONCEPT MOD",
        code(*CODE_ALGORITHM_NAME),
        "PyMedPhys gamma",
    )
    algorithm_version = text_item(
        "HAS CONCEPT MOD",
        code(*CODE_ALGORITHM_VERSION),
        "0.41.0",
    )

    group = item("CONTAINER", "CONTAINS", code(*CODE_GROUP))
    group.ContinuityOfContent = "SEPARATE"
    group_children = [image_item(ref_ds), image_item(eval_ds)]

    finding = CODE_FINDING_GAMMA
    unit_none = ("1", UCUM, "no units")
    unit_pct = ("%", UCUM, "%")
    unit_mm = ("mm", UCUM, "mm")
    for key, value, units in (
        ("GAMMA-PASS-RATE", numbers["pass_rate"], unit_pct),
        ("GAMMA-POINTS", numbers["analysed"], unit_none),
        ("GAMMA-FAILS", numbers["failing"], unit_none),
        ("GAMMA-MEAN", numbers["mean"], unit_none),
        ("GAMMA-MAX", numbers["max"], unit_none),
        ("GAMMA-DOSE-CRIT", dose_pct, unit_pct),
        ("GAMMA-DIST-CRIT", dist_mm, unit_mm),
        ("GAMMA-CUTOFF", low_cutoff, unit_pct),
    ):
        group_children.append(num_item(local(key), value, units, finding))

    group.ContentSequence = Sequence(group_children)
    measurements.ContentSequence = Sequence(
        [algorithm, algorithm_version, group]
    )
    ds.ContentSequence = Sequence([measurements])

    # -- file meta -------------------------------------------------------
    ds.file_meta = Dataset()
    ds.file_meta.MediaStorageSOPClassUID = SR_SOP_CLASS
    ds.file_meta.MediaStorageSOPInstanceUID = uid
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta.ImplementationClassUID = "1.2.826.0.1.3680043.8.498.1"
    ds.file_meta.ImplementationVersionName = "PYMGAMMA_DEMO_01"
    return ds


def build_seg(ref_ds, mask, description):
    """Binary Segmentation (PS3.3 A.51) on the reference dose grid."""
    now = datetime.datetime.now()
    uid = generate_uid()
    frames, rows, cols = mask.shape
    assert (frames, rows, cols) == (
        int(ref_ds.NumberOfFrames),
        int(ref_ds.Rows),
        int(ref_ds.Columns),
    )

    ds = Dataset()
    ds.SpecificCharacterSet = "ISO_IR 192"
    ds.ImageType = ["DERIVED", "PRIMARY"]
    ds.SOPClassUID = SEG_SOP_CLASS
    ds.SOPInstanceUID = uid
    ds.AcquisitionDate = now.strftime("%Y%m%d")
    ds.AcquisitionTime = now.strftime("%H%M%S")
    ds.StudyDate = ref_ds.StudyDate if "StudyDate" in ref_ds else ""
    ds.StudyTime = ref_ds.StudyTime if "StudyTime" in ref_ds else ""
    ds.ContentDate = now.strftime("%Y%m%d")
    ds.ContentTime = now.strftime("%H%M%S")
    ds.AccessionNumber = ""
    ds.Modality = "SEG"
    ds.Manufacturer = "PyMedPhys"
    ds.ReferringPhysicianName = ""
    ds.SeriesDescription = description
    ds.ManufacturerModelName = "pymedphys gamma"
    ds.SoftwareVersions = "0.41.0"
    ds.InstanceNumber = 1
    ds.PatientName = ref_ds.PatientName
    ds.PatientID = ref_ds.PatientID
    ds.PatientBirthDate = ""
    ds.PatientSex = ""
    ds.StudyInstanceUID = ref_ds.StudyInstanceUID
    ds.SeriesInstanceUID = generate_uid()
    ds.StudyID = ""
    ds.SeriesNumber = 1
    ds.FrameOfReferenceUID = ref_ds.FrameOfReferenceUID
    ds.PositionReferenceIndicator = ""
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.NumberOfFrames = frames
    ds.Rows = rows
    ds.Columns = cols
    ds.BitsAllocated = 1
    ds.BitsStored = 1
    ds.HighBit = 0
    ds.PixelRepresentation = 0
    ds.LossyImageCompression = "00"

    ds.SegmentationType = "BINARY"
    segment = Dataset()
    segment.SegmentedPropertyCategoryCodeSequence = Sequence(
        [code("GAMMA-FAIL", LOCAL, "Gamma failure region")]
    )
    segment.SegmentNumber = 1
    segment.SegmentLabel = "gamma>1"
    segment.SegmentDescription = description
    segment.SegmentAlgorithmType = "AUTOMATIC"
    segment.SegmentAlgorithmName = "PyMedPhys gamma"
    segment.RecommendedDisplayCIELabValue = [34734, 53456, 50115]
    segment.SegmentedPropertyTypeCodeSequence = Sequence(
        [code("GAMMA-GT1", LOCAL, "Gamma index above 1")]
    )
    ds.SegmentSequence = Sequence([segment])
    ds.ContentLabel = "GAMMA"
    ds.ContentDescription = "Gamma index above 1"
    ds.ContentCreatorName = "PyMedPhys"

    # -- geometry of every frame on the dose grid ------------------------
    ipp = [float(v) for v in ref_ds.ImagePositionPatient]
    iop = [float(v) for v in ref_ds.ImageOrientationPatient]
    spacing = [float(v) for v in ref_ds.PixelSpacing]
    normal = np.cross(np.array(iop[:3]), np.array(iop[3:]))
    offsets = [float(v) for v in ref_ds.GridFrameOffsetVector]
    # Grid Frame Offset Vector is either relative to the first plane
    # (PS3.3 C.8.8.3.2 option a: first element 0) or absolute patient z
    # (option b: first element equals Image Position (Patient) z and the
    # orientation is the identity axial orientation). Only in the relative
    # form do the offsets get added to the first plane position.
    absolute_offsets = (
        offsets
        and iop == [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
        and offsets[0] == ipp[2]
    )

    shared = Dataset()
    plane_measures = Dataset()
    plane_measures.PixelSpacing = spacing
    shared.PixelMeasuresSequence = Sequence([plane_measures])
    plane_orientation = Dataset()
    plane_orientation.ImageOrientationPatient = iop
    shared.PlaneOrientationSequence = Sequence([plane_orientation])
    ds.SharedFunctionalGroupsSequence = Sequence([shared])

    dimension_uid = generate_uid()
    org = Dataset()
    org.DimensionOrganizationUID = dimension_uid
    ds.DimensionOrganizationSequence = Sequence([org])
    index = Dataset()
    index.DimensionOrganizationUID = dimension_uid
    # One dimension (frame order). The Dimension Index Pointer must not point
    # at Frame Content Sequence (0020,9111) or Dimension Index Values
    # (0020,9157) (PS3.3 C.7.6.17.1); it points at the attribute whose value
    # carries the frame's index within the Frame Content Sequence, so the
    # Functional Group Pointer names that sequence (PS3.3 C.7.6.17 Table
    # C.7.6.17-2).
    index.DimensionIndexPointer = Tag(0x0020, 0x9156)  # Frame Acquisition Number
    index.FunctionalGroupPointer = Tag(0x0020, 0x9111)  # Frame Content Sequence
    ds.DimensionIndexSequence = Sequence([index])

    per_frame = []
    for k in range(frames):
        group_item = Dataset()

        content = Dataset()
        # Exactly one index per Dimension Index Sequence item (PS3.3
        # C.7.6.17.1), and the referenced attribute carries the same ordinal.
        content.DimensionIndexValues = [k + 1]
        content.FrameAcquisitionNumber = k + 1
        group_item.FrameContentSequence = Sequence([content])

        position = Dataset()
        if absolute_offsets:
            position.ImagePositionPatient = [ipp[0], ipp[1], offsets[k]]
        else:
            position.ImagePositionPatient = [
                ipp[i] + normal[i] * offsets[k] for i in range(3)
            ]
        group_item.PlanePositionSequence = Sequence([position])

        segment_id = Dataset()
        segment_id.ReferencedSegmentNumber = 1
        group_item.SegmentIdentificationSequence = Sequence([segment_id])

        derivation = Dataset()
        derivation.DerivationCodeSequence = Sequence(
            [code("113076", DCM, "Segmentation")]
        )
        source = Dataset()
        source.ReferencedSOPClassUID = ref_ds.SOPClassUID
        source.ReferencedSOPInstanceUID = ref_ds.SOPInstanceUID
        source.PurposeOfReferenceCodeSequence = Sequence(
            [code("121322", DCM, "Source image for segmentation")]
        )
        derivation.SourceImageSequence = Sequence([source])
        group_item.DerivationImageSequence = Sequence([derivation])

        per_frame.append(group_item)
    ds.PerFrameFunctionalGroupsSequence = Sequence(per_frame)

    # -- referenced series ------------------------------------------------
    series_ref = Dataset()
    series_ref.SeriesInstanceUID = ref_ds.SeriesInstanceUID
    instance_ref = Dataset()
    instance_ref.ReferencedSOPClassUID = ref_ds.SOPClassUID
    instance_ref.ReferencedSOPInstanceUID = ref_ds.SOPInstanceUID
    series_ref.ReferencedInstanceSequence = Sequence([instance_ref])
    ds.ReferencedSeriesSequence = Sequence([series_ref])

    # -- Pixel Data: bit packed, continuous across frames, even length ----
    bits = np.ascontiguousarray(mask.astype(np.uint8)).ravel()
    packed = np.packbits(bits, bitorder="little").tobytes()
    if len(packed) % 2:
        packed += b"\x00"
    ds.PixelData = packed
    ds["PixelData"].VR = "OB"

    ds.file_meta = Dataset()
    ds.file_meta.MediaStorageSOPClassUID = SEG_SOP_CLASS
    ds.file_meta.MediaStorageSOPInstanceUID = uid
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta.ImplementationClassUID = "1.2.826.0.1.3680043.8.498.1"
    ds.file_meta.ImplementationVersionName = "PYMGAMMA_DEMO_01"
    return ds


def run_gamma(ref_ds, eval_ds, dose_pct, dist_mm, low_cutoff, local_gamma):
    """Run PyMedPhys's gamma and reduce it to the SR/SEG inputs.

    pymedphys is imported here, not at module level, so this module imports
    without it installed; only running the analysis needs it.
    """
    import logging

    from pymedphys import gamma
    from pymedphys.dicom import zyx_and_dose_from_dataset

    axes_ref, dose_ref = zyx_and_dose_from_dataset(ref_ds)
    axes_eval, dose_eval = zyx_and_dose_from_dataset(eval_ds)
    # pymedphys 0.41 logs to the root logger and one of its INFO calls mis-formats a numpy scalar; raising the root level for the duration of the call keeps the demo log clean.
    root_logger = logging.getLogger()
    previous_level = root_logger.level
    root_logger.setLevel(logging.WARNING)
    try:
        gamma = gamma(
            axes_ref,
            dose_ref,
            axes_eval,
            dose_eval,
            dose_pct,
            dist_mm,
            lower_percent_dose_cutoff=low_cutoff,
            local_gamma=local_gamma,
        )
    finally:
        root_logger.setLevel(previous_level)
    analysed_mask = np.isfinite(gamma)
    analysed = int(analysed_mask.sum())
    passing = int((gamma[analysed_mask] <= 1.0).sum())
    failing = analysed - passing
    numbers = {
        "pass_rate": round(100.0 * passing / analysed, 4),
        "analysed": analysed,
        "failing": failing,
        "mean": round(float(np.nanmean(gamma)), 4),
        "max": round(float(np.nanmax(gamma)), 4),
    }

    failure = (gamma > 1.0).astype(np.uint8)
    failure[~analysed_mask] = 0
    description = "Gamma index above 1 (%.1f%%/%.1f mm, %s, cutoff %.0f%%)" % (
        dose_pct,
        dist_mm,
        "local" if local_gamma else "global",
        low_cutoff,
    )
    return {
        "gamma": gamma,
        "numbers": numbers,
        "mask": failure,
        "description": description,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--study-dir",
        required=True,
        type=pathlib.Path,
        help="directory holding original_dose_beam_4.dcm and logfile_dose_beam_4.dcm",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=pathlib.Path,
        help="directory to write sr_gamma.dcm and seg_gamma.dcm",
    )
    parser.add_argument("--dd", type=float, default=DEFAULT_DOSE_PCT,
                        help="dose difference criterion, %% (default 0.5)")
    parser.add_argument("--dta", type=float, default=DEFAULT_DIST_MM,
                        help="distance-to-agreement criterion, mm (default 0.5)")
    parser.add_argument("--local", action="store_true", default=DEFAULT_LOCAL_GAMMA,
                        help="use local (per-voxel) gamma")
    parser.add_argument("--cutoff", type=float, default=DEFAULT_LOW_CUTOFF,
                        help="lower percent dose cutoff, %% (default 20)")
    args = parser.parse_args(argv)

    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    ref_ds = pydicom.dcmread(args.study_dir / "original_dose_beam_4.dcm")
    eval_ds = pydicom.dcmread(args.study_dir / "logfile_dose_beam_4.dcm")

    result = run_gamma(
        ref_ds, eval_ds, args.dd, args.dta, args.cutoff, args.local,
    )
    numbers = result["numbers"]
    failure = result["mask"]

    print(
        "gamma %.1f%%/%.1f mm local=%s cutoff=%.0f%%  pass=%.4f%% "
        "analysed=%d failing=%d mean=%.4f max=%.4f"
        % (
            args.dd,
            args.dta,
            args.local,
            args.cutoff,
            numbers["pass_rate"],
            numbers["analysed"],
            numbers["failing"],
            numbers["mean"],
            numbers["max"],
        )
    )
    print("mask frames=%d voxels-set=%d" % (failure.shape[0], int(failure.sum())))

    sr = build_sr(ref_ds, eval_ds, numbers, args.dd, args.dta, args.cutoff)
    seg = build_seg(ref_ds, failure, result["description"])

    sr_path = out / "sr_gamma.dcm"
    seg_path = out / "seg_gamma.dcm"
    sr.save_as(sr_path, enforce_file_format=True)
    seg.save_as(seg_path, enforce_file_format=True)
    print("wrote", sr_path, sr_path.stat().st_size, "bytes  SOP", sr.SOPInstanceUID)
    print("wrote", seg_path, seg_path.stat().st_size, "bytes  SOP", seg.SOPInstanceUID)


if __name__ == "__main__":
    main()
