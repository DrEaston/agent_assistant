# Model 1: self-supervised denoiser (plan for Phase 1)

Project #18 (OpenAI Residency). A plan only: nothing here changes a live page or saves anything in Dieter. The
model code is written by Curtis in the separate study repository; this is the brief he and Claude work from.
Claude stays one step ahead (writes the done-test for each step); Curtis writes the solutions.

## Question

Can a small network, trained with no clean "ground truth", remove shot noise from calcium movies so that cell
traces get cleaner without losing real events? Practice and a baseline: this ground is well covered
(DeepInterpolation, Noise2Void, Noise2Self). The value is a working, honestly evaluated pipeline he understands
end to end.

## The idea (DeepInterpolation-style)

Noise in each frame is independent of the noise in neighbouring frames, but the signal is shared. So train a network
to predict frame t from the frames around it, **leaving frame t out of the input**. It can only predict what is
shared (the signal), never the noise in t. Loss: mean squared error between prediction and the real frame t.

## Steps (each ends with a done-test)

1. **Data loader.** Read one recording's frames into a (frames, height, width) array; crop to patches (e.g. 64x64);
   split by **time block**, never random frames (neighbours leak). Done when a test shows no frame appears in both
   train and validation windows.
2. **Baselines first.** (a) Mean of the neighbouring frames; (b) per-pixel temporal median filter. Score both
   (metrics below). The network must beat these or the result is "no gain".
3. **Model.** Input: N frames before and N after (start N=5), frame t removed, stacked as channels. A small
   U-Net (3 levels). Output: frame t. Done when a shape test and an overfit-one-batch test pass.
4. **Training loop.** Adam, learning rate warm-up then decay, validation every epoch, checkpoint the best, fixed
   random seed. Log train and validation loss per epoch.
5. **Evaluation (the part that matters).** Held-out time block, three checks:
   - Pixel level: validation MSE against the baselines.
   - Trace level: take the cell outlines (ROIs), compute dF/F traces from the raw and the denoised movie; compare
     noise (spread of the quiet stretches) and **event preservation** (peak height and timing of the large events).
   - Failure check: a synthetic movie with known events; the denoiser must not invent or erase them.
6. **Ablations.** Neighbour count N (2, 5, 10); with and without the skip connections; patch size. One table.
7. **Write-up.** One page: what was done, the table, what failed. Reviewed with `docs/review_process.md`.

## Data notes (no recordings in this repository, which is public)

- The recordings are MetaMorph TIFF frame sets, one 16-bit file per frame. Step 1 turns one recording into a single
  array file on his machine; start with a recording of 1,201 frames.
- Start with one recording to get the loop working, then train on several and test on a **different recording**
  (a stronger test than a held-out time block).
- The checks need real cell outlines from his existing ROI files. If a recording has none, step 5's trace check
  uses the pixel level plus the synthetic movie only.
- Publishing any still from the data is still to be checked: nothing real is committed, quoted or shown here.

## Compute

A laptop GPU or free-tier notebook is enough at 64x64 patches. No paid compute is planned; spending any would
be asked first.

## Decisions for Curtis

1. **Start date and hours:** the plan starts Dec 14 at about 8 h/week. *Answered Dec 5: the start date is good.*
2. **First recording:** which single recording to start on (suggestion: a complete one with cell outlines).
   *Answered Dec 5: a repository is to be connected that can say which recording is good. Until it is, step 1 waits
   on that; nothing here picks one.*
3. **Where the code lives:** the study repository stays local with no GitHub remote. Keep it so, or make it a
   public repository for the portfolio once the data question (publishing a sample) is settled?
