# Offline calcium review

Double-click **index.html** in a current desktop browser. It works from disk with no server or internet.
Choose **Try synthetic data** for an invented example with 48 frames and two groups sharing region IDs.
For a new run, select both UTF-8 CSV files and click **Open pair**. Keep private files and exports outside the repository.

- **frame_errors.csv** needs one unique nonnegative integer `frame` per row and a nonnegative MSE for
  each model on that same row. For example, use `frame,Independent_mse,Original_mse,Random_mse`.
  Bare method names and an MSE prefix also work. Supply at least two models. Raw is the reference.
- **region_details.csv** needs
  `group,method,region,y,x,correlation,amplitude_ratio,peak_shift,peak_frame,active,changed`.
  Include one Raw and one row for each model per exact group and region pair. Method names ignore
  case and surrounding spaces. Use numeric coordinates, observed frame IDs for peaks and 0/1 or
  true/false for flags. Blank correlation, ratio or shift displays as a dash.

Choose A and B. Drag across the chart to select an inclusive window, or type the endpoints.
Bars are equally spaced by sample, even across gaps. Sort by B minus A to see the biggest error
increases or decreases. Group and disagreement filters apply only to regions. Group counts use all
Raw peaks in the window before disagreement filtering. For example, on the synthetic pair with
Independent as A and Original as B, select North and frames 0 through 7. Two of six regions qualify.
One disagrees with Raw for A and both disagree for B.

The peak filter keeps paired regions together even when a model shifts its peak across a boundary.
The files contain run-level flags, not activity traces. The viewer cannot recompute them for a window,
verify that both files came from the same run, or detect frames absent from all columns and peaks.
Lower MSE does not establish a biological improvement.

**Save notes & filters** downloads JSON with the source names, selections and observations.
It excludes CSV contents. Save before switching runs or closing the tab. There is no automatic storage
or JSON import. **Print review** includes all filtered rows and notes, so check the page count for large runs.

Another offline viewer can reuse the first script block's `parse` and `compare` functions without a DOM.
Run the fixture tests with Node.js on PATH and `python -m unittest discover -s tests -p test_calcium_review.py`.
