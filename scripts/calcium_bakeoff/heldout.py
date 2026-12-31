"""Prepare private, frame-ordered recordings for the held-out SUPPORT check."""
import argparse
import hashlib
from pathlib import Path
import re
import tempfile

from scripts.research_artifacts import outside_git


def frame_files(folder):
    """One full-size time series. Never mix previews, stills, movies or gaps."""
    frames = {}
    series = set()
    for path in folder.iterdir():
        match = re.fullmatch(r"(.+_FITC_.+_\d+)_t(\d+)\.tiff?", path.name, re.I)
        if match and path.is_file():
            series.add(match[1].lower())
            number = int(match[2])
            if number in frames:
                raise ValueError("Duplicate frame number")
            frames[number] = path
    if len(series) != 1 or len(frames) < 2 or min(frames) not in (0, 1) or max(frames)-min(frames)+1 != len(frames):
        raise ValueError("Expected one continuous full-size FITC movie per folder")
    return [frames[i] for i in sorted(frames)]


def stack(folder, output):
    import numpy as np
    import tifffile

    files = frame_files(folder)
    parent = outside_git(output.parent)
    if output.suffix != ".npy" or output.exists():
        raise ValueError("Choose a new .npy file")
    # Stream a frame at a time. An interrupted import must never look complete.
    with tempfile.TemporaryDirectory(dir=parent) as tmp:
        partial = Path(tmp) / "stack.npy"
        with partial.open("wb") as stream:
            for index, path in enumerate(files):
                frame = tifffile.imread(path)
                if index == 0:
                    shape, dtype = frame.shape, frame.dtype
                    np.lib.format.write_array_header_1_0(stream, dict(
                        descr=dtype.str, fortran_order=False, shape=(len(files), *shape)))
                if frame.ndim != 2 or frame.shape != shape or frame.dtype != dtype:
                    raise ValueError("Expected matching grayscale frames")
                stream.write(frame.tobytes())
        output.hardlink_to(partial)


def recordings(folder, training):
    """Accept prepared arrays or numbered frame folders in a private staging area."""
    import numpy as np

    if not folder.is_dir():
        raise ValueError("Missing held-out recordings")
    for index in (1, 2, 3):
        source = folder / str(index)
        target = folder / f"{index}.npy"
        if source.is_dir() and not target.exists():
            stack(source, target)
    paths = sorted(folder.glob("*.npy"))
    if len(paths) not in (2, 3):
        raise ValueError("Supply two or three held-out recordings")

    def digest(movie):
        return hashlib.sha256(np.ascontiguousarray(movie)).digest()

    seen = {digest(training)}
    for path in paths:
        movie = np.load(path, mmap_mode="r", allow_pickle=False)
        if movie.ndim != 3 or movie.dtype.kind not in "uif":
            raise ValueError("Expected a grayscale time series")
        seen.add(digest(movie))
    if len(seen) != len(paths) + 1:
        raise ValueError("Recordings must be distinct from training and each other")
    return paths


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    stack(args.folder, args.output)
