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

## Look at the results

Open `scripts/calcium_review/index.html`, choose `frame_errors.csv` and `region_details.csv` from the output
folder, click **Open pair**. `scorecard.json` has the summary table that also prints at the end of the run.
