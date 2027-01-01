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


def _digest(movie):
    """Hash decoded pixels in frame order, independent of file headers and layout."""
    import numpy as np

    if movie.ndim != 3 or movie.dtype.kind not in "uif":
        raise ValueError("Expected a grayscale time series")
    digest = hashlib.sha256()
    for start in range(0, len(movie), 16):
        # Catch re-saved copies in another numeric dtype without copying a whole movie.
        digest.update(np.ascontiguousarray(movie[start:start + 16], dtype="<f8"))
    return digest.digest()


def recordings(folder, training):
    return staged_movies(folder, training)[0]


def staged_movies(folder, training, pool_dir=None):
    """Validate all staged movies before any fit. Keep each pool member separate."""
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

    seen = {_digest(training)}

    def distinct(path):
        movie = np.load(path, mmap_mode="r", allow_pickle=False)
        key = _digest(movie)
        if key in seen:
            raise ValueError("Recordings must be distinct from training and each other")
        seen.add(key)
        return movie, key.hex()

    for path in paths:
        distinct(path)
    pool = []
    if pool_dir and Path(pool_dir).is_dir():
        pool = [distinct(path) for path in sorted(Path(pool_dir).glob("*.npy"))]
    return paths, pool


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    stack(args.folder, args.output)
