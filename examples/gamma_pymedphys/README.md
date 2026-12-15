# gamma_pymedphys - the performer half of the PyMedPhys loop

A runnable gamma-analysis demo that closes the loop for the public PyMedPhys
discussion #2250: a requester (SlicerUPS) creates a UPS-RS workitem, the
origin (any UPS-RS/DICOMweb server) queues it, this performer claims it,
runs PyMedPhys's own gamma (`pymedphys.gamma` + `pymedphys.dicom.zyx_and_dose_from_dataset`), and
reports back an Enhanced SR (TID 1500) plus a BINARY SEG - standard DICOM
objects written with pydicom only. PyMedPhys is the library, SlicerUPS is
the requester, this folder is the performer.

Five files:

- `prep_pair.py` - tags the two PyMedPhys RTDOSE with a Study/Series UID so
  a PACS can hang them on a study (nothing else is touched).
- `make_eval_dose.py` - builds the evaluation RTDOSE as the reference dose
  shifted by a few millimetres (the simulated-delivery error).
- `make_base.py` - synthesizes a base CT series on the reference dose grid's
  Frame of Reference and geometry (fallback when no real CT is available).
- `emit_gamma.py` - the analysis: gamma -> Enhanced SR (TID 1500) + SEG with
  bit-packed continuous PixelData, pydicom only.
- `gamma_performer.py` - the UPS-RS station script. It learns the two input
  instances and the criteria FROM the workitem, not from its own config.

## Preparation (real data)

The primary flow uses the public Weasis RT demo archive, which ships a real
breast boost plan (a 98-slice CT, a real RTDOSE, RTSTRUCT and RTPLAN); the
files are a public demo listed at https://weasis.org/demo-archive/demo/rt.xml:

1. fetch the demo archive (rt.xml resolves the CT slices, RTDOSE, RTSTRUCT
   and RTPLAN);
2. build the evaluation RTDOSE from the reference:

   ```sh
   python examples/gamma_pymedphys/make_eval_dose.py --ref <rtdose.dcm> --out <study_dir>
   ```

3. STOW the CT slices, the reference RTDOSE and the evaluation RTDOSE (and
   the RTSTRUCT/RTPLAN) into the study;
4. run the requester and the performer as below;
5. open the study in Weasis: the RT Tool shows the structures and plan, the
   Isodoses/Colorwash show the dose over the real CT, and the SEG shows the
   gamma>1 region.

When no real CT is available, `make_base.py` synthesizes a base CT series on
the reference dose grid's Frame of Reference and geometry instead.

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

The real-data flow uses the Weasis RT demo archive
(https://weasis.org/demo-archive/demo/rt.xml) as the source of the CT,
RTDOSE, RTSTRUCT and RTPLAN; `make_eval_dose.py` derives the evaluation from
the archive's RTDOSE.

The two PyMedPhys RTDOSE remain the fallback pair (from PyMedPhys's
`data_path`, Zenodo record 3382023):

| file | sha1 |
| --- | --- |
| `original_dose_beam_4.dcm` (reference) | `DEA5E9206A5423D9388046F902E83F620B59686F` |
| `logfile_dose_beam_4.dcm` (evaluation) | `AD2FC7F24C4E37582F75EAFF9B1C0477D5324673` |
