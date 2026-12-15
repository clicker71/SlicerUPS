# gamma_pymedphys - the performer half of the PyMedPhys loop

A runnable gamma-analysis demo that closes the loop for the public PyMedPhys
discussion #2250: a requester (SlicerUPS) creates a UPS-RS workitem, the
origin (any UPS-RS/DICOMweb server) queues it, this performer claims it,
runs PyMedPhys's own gamma (`pymedphys.gamma` + `pymedphys.dicom.zyx_and_dose_from_dataset`), and
reports back an Enhanced SR (TID 1500) plus a BINARY SEG - standard DICOM
objects written with pydicom only. PyMedPhys is the library, SlicerUPS is
the requester, this folder is the performer.

Four files:

- `prep_pair.py` - tags the two PyMedPhys RTDOSE with a Study/Series UID so
  a PACS can hang them on a study (nothing else is touched).
- `make_base.py` - synthesizes a 152-slice base CT series on the reference
  dose grid's Frame of Reference and geometry (pydicom + numpy only).
- `emit_gamma.py` - the analysis: gamma -> Enhanced SR (TID 1500) + SEG with
  bit-packed continuous PixelData, pydicom only.
- `gamma_performer.py` - the UPS-RS station script. It learns the two input
  instances and the criteria FROM the workitem, not from its own config.

## Preparation

After `prep_pair.py` tags the pair, run `make_base.py` and STOW the 152 CT
slices together with the two RTDOSE, BEFORE creating the workitem or opening
the study in Weasis:

```sh
python examples/gamma_pymedphys/prep_pair.py --src <pymedphys_data_path> --out <study_dir>
python examples/gamma_pymedphys/make_base.py --ref <study_dir>/original_dose_beam_4.dcm --out <study_dir>/base_ct
# then STOW the two RTDOSE plus the base_ct_*.dcm slices into the study
```

Weasis shows RTDOSE and SEG only as overlays on a base image series linked by
Frame of Reference UID, so the demo study needs a base series; it is
synthetic and labelled as such.

## The two commands

Requester (creates the workitem, names the two dose instances and the
criteria):

```sh
python scripts/run_ups.py --root http://host:8024/dicomweb run \
    --study <StudyUID> --code 99CLARUS:GAMMA \
    --instance <RTDOSE class>:<ref SOP> --instance <RTDOSE class>:<eval SOP> \
    --param REF_SOP_UID=UIDREF=<ref SOP> --param EVAL_SOP_UID=UIDREF=<eval SOP> \
    --param DOSE_PCT=NUMERIC=0.5 --param DIST_MM=NUMERIC=0.5 \
    --param LOW_CUTOFF=NUMERIC=20 --param LOCAL_GAMMA=TEXT=1 \
    --station GAMMA
```

The requester echoes the request (instances and parameters) to stdout before
posting, so the demo log shows exactly what was sent.

Performer (claims, computes, STOWs, completes):

```sh
python examples/gamma_pymedphys/gamma_performer.py \
    --root http://host:8024/dicomweb --station GAMMA --once
```

## Demo-only dependencies

`prep_pair.py`, `emit_gamma.py` and `gamma_performer.py` import pymedphys,
numba, pydicom and numpy. None of them are installed by the package: they are
demo-only, and the performer imports pymedphys lazily so this folder imports
without it. Install them in a venv:

```sh
pip install pymedphys==0.41.0 pydicom numpy
```

(numba is a pymedphys dependency, pulled in automatically.)

## Limitations

If this performer claims a workitem, fails, and the CANCELED transition is
then also refused, the workitem stays IN PROGRESS and the SCHEDULED-only
search loop never revisits it - an operator must release it by hand.

## Source files

The two RTDOSE come from PyMedPhys's `data_path` (Zenodo record 3382023):

| file | sha1 |
| --- | --- |
| `original_dose_beam_4.dcm` (reference) | `DEA5E9206A5423D9388046F902E83F620B59686F` |
| `logfile_dose_beam_4.dcm` (evaluation) | `AD2FC7F24C4E37582F75EAFF9B1C0477D5324673` |
