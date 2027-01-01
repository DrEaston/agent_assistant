# Calcium denoising bake-off

Two self-supervised denoisers and two honest baselines, scored on biology rather than just MSE, and exported
as the two CSVs that `scripts/calcium_review/index.html` opens.

- **SUPPORT** (`models.BlindSpot3DUNet`): a 3D U-Net that sees only frames t-k..t-1 and t+1..t+k, with a spatial
  blind-spot mask. Every window is checked so frame t can never be in its own input.
- **ConvAttn** (`models.ConvAttnDenoiser`): 2D encoder, temporal self-attention across the window, 2D decoder.
  Its loss is L1 weighted up where the true frame jumped from the last one, so population waves aren't blurred.
- **Mean4 / Median4**: the mean and median of the same four neighbours (k=2).
- Metrics (`metrics.py`): per-frame MSE and PSNR; per region dF/F SNR gain, amplitude ratio, peak shift, trace
  correlation, non-negative AR(1) spike-deconvolution correlation; false-activity rate on silent regions.
  On `--synthetic` the reference is the noise-free ground truth; on a real movie it is the raw recording, so
  correlation and ratio measure how much a method changes the signal, not how close it is to the truth.

Torch and numpy are not in `requirements.txt`. Without torch only the baselines run, so the tests work anywhere.
Nothing starts a GPU run by itself.

## Run it on Bertha (RTX 3090)

```
python scripts/calcium_bakeoff/run_bakeoff.py --synthetic --device cuda --epochs 20 --out D:\bakeoff\synthetic
python scripts/calcium_bakeoff/run_bakeoff.py --movie D:\recordings\071517_p4_FITC_s3_deepctx_004.npy --device cuda --epochs 10 --max-vram-gb 20 --out D:\bakeoff\run1
```

A `.npy` movie is frames x height x width. A `.tif` needs `tifffile`. Keep movies and outputs outside the repository.
Training uses the first 70% of frames, scoring the last 30%, with the same split for every method. Real
recordings have no labelled cells, so the liveliest 16x16 tiles stand in as `cells` and the flattest as `silent`.

## Check transfer on unseen recordings

Use two or three full-size FITC time series from different days. Keep them outside Git.
Put one series per numbered folder (`1`, `2`, optionally `3`) under a private `heldout`
directory beside the training movie. To use another location, set `DIETER_CALCIUM_HELDOUT_DIR`
on the companion. The Lab recipe **Run Held-out SUPPORT k8** stacks the numbered folders on
first use, ignoring thumbnails and stills. Existing arrays take precedence. For a new set,
use a fresh directory. Alternatively, prepare one array per movie ahead of time with NumPy
and tifffile, using a separate output file each time.

```
python -m scripts.calcium_bakeoff.heldout <frame-folder> <private-directory>/1.npy
```

Arrays are numbered in filename order. The fit uses only the original training movie,
with the context sweep's k=8, default loss and gap of 16. Each new recording uses its
own 70/30 split for region selection and evaluation. SUPPORT must beat both filters
on dF/F SNR gain without losing on any of the three biological guardrails. This
standalone check never changes the campaign winner.

**Run Held-out SUPPORT Adapt (CUDA)** reuses those same arrays, splits, regions and filters.
All three k=8 models use Anscombe L1. Each movie is divided by its own training-block
99.5th percentile, with predictions converted back to counts before evaluation.
ZeroShotAnscombe keeps the P4 weights. SelfSupTarget trains from scratch on each target.
P4Finetune starts independently from the original P4 weights for three epochs at one tenth
the learning rate. The notebook checks each model against both filters per recording.
Only the highest dF/F SNR model on the first recording appears in the local comparison
clip. This experiment is outside the campaign ladder.

## Look at the results

For real recordings with trained models, open `comparison.png` in a browser. This looping
animated PNG uses Pillow, up to 180 consecutive scored frames at 80 ms per frame, and one
fixed raw brightness range for all three panels. It shows the highest dF/F SNR gain among
trained models for the first scored recording, including across sweep settings. If no gain is
defined, the lowest mean squared error is used and labelled in the clip. The transfer
check shows the first unseen recording. This visual comparison does not promote a campaign
winner. There is no ground truth on real recordings, so smoothness alone cannot prove accuracy.

The clip stays in the private output directory outside Git. With private Lab backups enabled,
look up the exact Drive name in the notebook. The notebook receives only the backup status
and a flag that a clip was saved.

Open `scripts/calcium_review/index.html`, choose `frame_errors.csv` and `region_details.csv` from the output
folder, click **Open pair**. `scorecard.json` has the summary table that also prints at the end of the run.
