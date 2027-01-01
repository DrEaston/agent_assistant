"""Denoisers for the bake-off. Torch is optional: importing this file never needs it.

Every method predicts frame t from its neighbours only, never from frame t itself.
"""
try:  # CI and the stdlib tests run without torch
    import torch
    from torch import nn
    TORCH_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised by the CPU-only CI
    torch = nn = None
    TORCH_AVAILABLE = False


def window_indices(t, k, total):
    """The 2k neighbour frames [t-k..t-1, t+1..t+k]. Never contains t; t must be an interior frame."""
    if not k <= t < total - k:
        raise ValueError(f"frame {t} needs {k} frames on each side; use interior frames only")
    idx = list(range(t - k, t)) + list(range(t + 1, t + k + 1))
    assert_no_center(idx, t)
    return idx


def assert_no_center(indices, t):
    """Anti-leakage check run on every window."""
    if t in indices:
        raise AssertionError(f"center frame {t} leaked into its own input window")


def interior_frames(total, k):
    return list(range(k, total - k))


def temporal_mean(frames, t, k=2):
    """Baseline: mean of the 2k neighbours (k=2 gives the 4-frame window)."""
    idx = window_indices(t, k, len(frames))
    return _combine([frames[i] for i in idx], "mean")


def temporal_median(frames, t, k=2):
    idx = window_indices(t, k, len(frames))
    return _combine([frames[i] for i in idx], "median")


def _combine(stack, how):
    if hasattr(stack[0], "shape"):
        import numpy as np
        return (np.mean if how == "mean" else np.median)(np.stack(stack), axis=0)
    out = []
    for ys in zip(*stack):
        row = []
        for vals in zip(*ys):
            s = sorted(vals)
            row.append(sum(s) / len(s) if how == "mean" else
                       (s[len(s) // 2] if len(s) % 2 else (s[len(s) // 2 - 1] + s[len(s) // 2]) / 2))
        out.append(row)
    return out


if TORCH_AVAILABLE:
    def _zero_residual(head):
        """Start at the neighbour mean, before learning any correction."""
        nn.init.zeros_(head.weight)
        nn.init.zeros_(head.bias)

    def _block3d(i, o):
        return nn.Sequential(nn.Conv3d(i, o, 3, padding=1), nn.GELU(), nn.Conv3d(o, o, 3, padding=1), nn.GELU())

    class BlindSpot3DUNet(nn.Module):
        """Choice A (SUPPORT / DeepCAD-RT style): 3D U-Net over the 2k neighbour frames.

        Input (B, 1, 2k, H, W) holds only neighbours; the centre frame is excluded by construction.
        The time axis is collapsed at the end to give the (B, 1, H, W) estimate of frame t.
        """

        def __init__(self, k=2, base=16):
            super().__init__()
            self.k = k
            self.enc1, self.enc2 = _block3d(1, base), _block3d(base, base * 2)
            self.pool = nn.MaxPool3d((1, 2, 2))
            self.up = nn.Upsample(scale_factor=(1, 2, 2), mode="trilinear", align_corners=False)
            self.dec = _block3d(base * 3, base)
            self.collapse = nn.Conv3d(base, 1, (2 * k, 1, 1))
            _zero_residual(self.collapse)

        def forward(self, window):
            if window.shape[2] != 2 * self.k:
                raise AssertionError("window must hold exactly the 2k neighbour frames (no centre frame)")
            e1 = self.enc1(window)
            e2 = self.enc2(self.pool(e1))
            d = self.dec(torch.cat([e1, self.up(e2)], dim=1))
            return window.mean(2) + self.collapse(d).squeeze(2)

    def spatial_blind_mask(shape, fraction=0.05, device="cpu", generator=None):
        """1 where a pixel is hidden from the input and scored in the loss (Noise2Self style)."""
        return (torch.rand(shape, device=device, generator=generator) < fraction).float()

    class ConvAttnDenoiser(nn.Module):
        """Choice B (SRDTrans inspired): 2D spatial encoder, temporal self-attention, spatial decoder."""

        def __init__(self, k=2, base=16, heads=4):
            super().__init__()
            self.k = k
            self.enc = nn.Sequential(nn.Conv2d(1, base, 3, padding=1), nn.GELU(),
                                     nn.Conv2d(base, base * 2, 3, padding=1, stride=2), nn.GELU())
            self.pos = nn.Parameter(torch.zeros(2 * k, base * 2))
            self.attn = nn.MultiheadAttention(base * 2, heads, batch_first=True)
            self.norm = nn.LayerNorm(base * 2)
            self.dec = nn.Sequential(nn.Upsample(scale_factor=2, mode="bilinear", align_corners=False),
                                     nn.Conv2d(base * 2, base, 3, padding=1), nn.GELU(),
                                     nn.Conv2d(base, 1, 3, padding=1))
            _zero_residual(self.dec[-1])

        def forward(self, window):
            b, _, t, h, w = window.shape
            if t != 2 * self.k:
                raise AssertionError("window must hold exactly the 2k neighbour frames (no centre frame)")
            f = self.enc(window.transpose(1, 2).reshape(b * t, 1, h, w))
            c, hh, ww = f.shape[1:]
            f = f.reshape(b, t, c, hh * ww).permute(0, 3, 1, 2).reshape(b * hh * ww, t, c) + self.pos
            f = self.norm(f + self.attn(f, f, f, need_weights=False)[0]).mean(dim=1)
            f = f.reshape(b, hh, ww, c).permute(0, 3, 1, 2)
            return window.mean(2) + self.dec(f)

    def _jump_weights(target, prev, weight):
        change = (target - prev).abs().detach()
        return 1.0 + weight * change / change.mean().clamp_min(1e-6)

    def hybrid_loss(pred, target, prev, weight=1.0, mask=None):
        """L1 plus a temporal-change term so fast population waves are not smoothed away.

        Pixels whose true value jumped from the previous frame count more (weight is detached),
        so a model that blurs a sudden wave pays more than one that blurs a quiet stretch.
        """
        err = (pred - target).abs() * _jump_weights(target, prev, weight)
        if mask is not None:
            return (err * mask).sum() / mask.sum().clamp(min=1)
        return err.mean()

    class DenoiseUNet(nn.Module):
        """Predict a residual on top of the neighboring frame mean."""
        def __init__(self, k=2, base=16):
            super().__init__()
            self.k = k
            self.enc = nn.Sequential(nn.Conv2d(2*k, base, 3, padding=1), nn.GELU())
            self.down = nn.Sequential(nn.MaxPool2d(2), nn.Conv2d(base, 2*base, 3, padding=1),
                                      nn.GELU(), nn.Conv2d(2*base, 2*base, 3, padding=1), nn.GELU())
            self.dec = nn.Sequential(nn.Conv2d(3*base, base, 3, padding=1), nn.GELU(),
                                     nn.Conv2d(base, 1, 3, padding=1))

        def forward(self, window):
            if window.shape[2] != 2*self.k:
                raise AssertionError("wrong neighbor count")
            x = self.enc(window[:, 0])
            up = nn.functional.interpolate(self.down(x), size=x.shape[-2:], mode="bilinear",
                                           align_corners=False)
            return window.mean(2) + self.dec(torch.cat([x, up], dim=1))

    def objective(name, pred, target, prev, scale, weight, mask=None):
        if name == "jump_l1":
            return hybrid_loss(pred, target, prev, weight, mask)

        def average(values):
            return values.mean() if mask is None else (values * mask).sum() / mask.sum().clamp_min(1)

        if name in ("anscombe_l1", "anscombe_mse", "hybrid_l1"):
            # Convert normalized intensities back to counts. Preserve a gradient below zero.
            def stabilize(x):
                return 2 * (x.clamp_min(0) * scale + .375).sqrt()
            err = (stabilize(pred) - stabilize(target)).abs() + (-pred).relu()
            if name == "hybrid_l1":
                # Match the stabilized slope to raw L1 at the training scale.
                # Keep full raw supervision in quiet regions. Bound the boost
                # on the stabilized half so a single noisy jump cannot dominate.
                jump = _jump_weights(target, prev, weight).clamp(1, 3)
                stabilized = err * ((scale + .375) ** .5 / scale)
                err = .5 * ((pred - target).abs() + jump * stabilized)
            elif name == "anscombe_mse":
                # Match RMS gradient magnitudes over supervised pixels. Freeze the
                # normalizers so the squared term still weights large errors more.
                mse = (pred - target).square()
                with torch.no_grad():
                    slope = torch.where(pred >= 0, scale / (pred.clamp_min(0) * scale + .375).sqrt(), 1.)
                    slope = slope * (err != 0)

                    a_scale = average(slope.square()).clamp_min(1e-12).sqrt()
                    m_scale = 2 * average(mse).clamp_min(1e-12).sqrt()
                err = .5 * (err / a_scale + mse / m_scale)
        elif name == "charbonnier_jump":
            err = ((pred - target).square() + 1e-3 ** 2).sqrt() * _jump_weights(target, prev, weight)
        elif name == "mse":
            err = (pred - target).square()
        elif name == "l1":
            err = (pred - target).abs()
        else:
            raise ValueError("Unknown loss")
        return average(err)
