#!/usr/bin/env python3
"""
cut.py - cut one subject out of an image (copied from gwengo/open-collage, MIT)

Library used by cutouts.py; it writes no results log of its own.
Source: https://github.com/gwengo/open-collage/blob/main/tools/cut.py

MIT License

Copyright (c) 2026 Gwen Goins and open-collage contributors

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the
following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial
portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO
EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
USE OR OTHER DEALINGS IN THE SOFTWARE.

Usage:
    uv run --with pillow --with numpy --with scipy scripts/images/cut.py SOURCE.jpg OUT.png --method flood
"""
import argparse
import sys
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

Image.MAX_IMAGE_PIXELS = 400_000_000
_SESSIONS = {}
ML_MODELS = {"ml-birefnet": "birefnet-general", "ml-isnet": "isnet-general-use", "ml-u2net": "u2net"}


def load(path, max_edge=None):
    im = Image.open(path)
    im.load()
    im = im.convert("RGB")
    if max_edge and max(im.size) > max_edge:
        s = max_edge / max(im.size)
        im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    return im


def border_pixels(a, frac=0.02):
    h, w = a.shape[:2]
    b = max(2, int(min(h, w) * frac))
    return np.concatenate([a[:b].reshape(-1, a.shape[-1]), a[-b:].reshape(-1, a.shape[-1]),
                           a[:, :b].reshape(-1, a.shape[-1]), a[:, -b:].reshape(-1, a.shape[-1])])


def to_lab(rgb):
    x = rgb.astype(np.float32) / 255.0
    x = np.where(x > 0.04045, ((x + 0.055) / 1.055) ** 2.4, x / 12.92)
    m = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]], np.float32)
    xyz = x @ m.T / np.array([0.9505, 1.0, 1.089], np.float32)
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    L = 116 * f[..., 1] - 16
    A = 500 * (f[..., 0] - f[..., 1])
    B = 200 * (f[..., 1] - f[..., 2])
    return np.stack([L, A, B], -1)


# ---------- methods ----------

def alpha_threshold(rgb, gamma=0.9):
    """Ink darkness becomes opacity. Paper level comes from the border."""
    lum = rgb.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    # paper is the most common bright tone, not the border (borders often hold plate marks or book edges)
    hist, edges = np.histogram(lum, bins=64, range=(0, 256))
    bright = np.arange(64) >= 20
    paper = edges[np.argmax(np.where(bright, hist, 0))] + 2
    ink = np.percentile(lum, 1.0)
    if paper - ink < 20:
        return np.zeros(lum.shape, np.float32)
    lo = ink + (paper - ink) * 0.08
    hi = paper - (paper - ink) * 0.12
    a = np.clip((hi - lum) / (hi - lo), 0, 1) ** gamma
    return a.astype(np.float32)


def alpha_flood(rgb, tol=None):
    """Flood the plain ground in from the border, in Lab colour distance."""
    small = Image.fromarray(rgb)
    s = 1.0
    if max(small.size) > 1600:
        s = 1600 / max(small.size)
        small = small.resize((round(small.width * s), round(small.height * s)), Image.LANCZOS)
    lab = to_lab(np.asarray(small))
    bg = np.median(border_pixels(lab), axis=0)
    # a ground lit unevenly: fit a plane through the border
    dist = np.linalg.norm(lab - bg, axis=-1)
    bd = border_pixels(dist[..., None]).ravel()
    if tol is None:
        tol = float(np.clip(np.percentile(bd, 95) * 1.6 + 4, 6, 28))
    near = dist < tol
    lab_cc, n = ndimage.label(near)
    edge_labels = np.unique(np.concatenate([lab_cc[0], lab_cc[-1], lab_cc[:, 0], lab_cc[:, -1]]))
    ground = np.isin(lab_cc, edge_labels[edge_labels > 0])
    # big enclosed patches of ground colour (inside a handle, between leaves) are ground too
    inner = near & ~ground
    lab2, n2 = ndimage.label(inner)
    big_inner = np.zeros_like(near)
    if n2:
        sizes = np.bincount(lab2.ravel())
        big = np.where(sizes > ground.size * 0.002)[0]
        big_inner = np.isin(lab2, big[big > 0])
    ground = ndimage.binary_opening(ground | big_inner, iterations=1)
    subject = ndimage.binary_closing(~ground, iterations=2)
    subject = ndimage.binary_fill_holes(subject) & ~big_inner
    # soft edge from colour distance in a thin band
    soft = np.clip((dist - tol * 0.6) / (tol * 0.8), 0, 1)
    band = ndimage.binary_dilation(subject, iterations=2) & ~ndimage.binary_erosion(subject, iterations=2)
    a = subject.astype(np.float32)
    a[band] = soft[band] * ndimage.binary_dilation(subject, iterations=1)[band]
    a = np.asarray(Image.fromarray((a * 255).astype(np.uint8)).resize((rgb.shape[1], rgb.shape[0]), Image.BILINEAR),
                   np.float32) / 255
    return a


def alpha_ml(rgb, method):
    from rembg import new_session, remove
    name = ML_MODELS[method]
    if name not in _SESSIONS:
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.enable_cpu_mem_arena = False
        so.intra_op_num_threads = 4
        _SESSIONS.clear()
        _SESSIONS[name] = new_session(name, sess_opts=so)
    im = Image.fromarray(rgb)
    work = im
    if max(im.size) > 1536:
        s = 1536 / max(im.size)
        work = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    m = remove(work, session=_SESSIONS[name], only_mask=True, post_process_mask=False)
    m = m.convert("L").resize(im.size, Image.BILINEAR)
    return np.asarray(m, np.float32) / 255


# ---------- shared finishing ----------

def keep_main(alpha, keep=0.02, min_frac=0.00005):
    solid = alpha > 0.5
    lab, n = ndimage.label(solid)
    if n == 0:
        return alpha
    sizes = np.bincount(lab.ravel())
    sizes[0] = 0
    biggest = sizes.max()
    good = np.where((sizes >= biggest * keep) & (sizes >= solid.size * min_frac))[0]
    mask = np.isin(lab, good)
    near = ndimage.binary_dilation(mask, iterations=3)
    return alpha * near


def decontaminate(rgb, alpha, ground):
    """Remove the ground colour mixed into half-transparent edge pixels."""
    a = alpha[..., None]
    c = rgb.astype(np.float32)
    g = np.asarray(ground, np.float32)
    with np.errstate(divide="ignore", invalid="ignore"):
        fg = (c - (1 - a) * g) / np.maximum(a, 1e-3)
    fg = np.where(a > 0.98, c, fg)
    return np.clip(fg, 0, 255).astype(np.uint8)


def crop_to_subject(rgba, pad=0.02):
    al = rgba[..., 3]
    ys, xs = np.where(al > 8)
    if len(xs) == 0:
        return rgba
    p = int(max(rgba.shape[:2]) * pad)
    y0, y1 = max(0, ys.min() - p), min(rgba.shape[0], ys.max() + p + 1)
    x0, x1 = max(0, xs.min() - p), min(rgba.shape[1], xs.max() + p + 1)
    return rgba[y0:y1, x0:x1]


def cut(src, method, max_edge=None, keep=0.02, tol=None, ink_only=False):
    im = load(src, max_edge)
    rgb = np.asarray(im)
    if method == "threshold":
        alpha = alpha_threshold(rgb)
    elif method == "flood":
        alpha = alpha_flood(rgb, tol)
    elif method in ML_MODELS:
        alpha = alpha_ml(rgb, method)
    else:
        raise SystemExit(f"unknown method {method}")
    if method == "threshold" and ink_only:
        pass
    else:
        alpha = keep_main(alpha, keep)
    ground = np.median(border_pixels(rgb), axis=0)
    fg = decontaminate(rgb, alpha, ground)
    if method == "threshold":
        # ink keeps its own colour; darken slightly so faint hatching survives on dark grounds
        fg = fg
    rgba = np.dstack([fg, (np.clip(alpha, 0, 1) * 255).astype(np.uint8)])
    rgba[rgba[..., 3] == 0, :3] = 0
    return crop_to_subject(rgba), im.size


def save_png(rgba, out, max_bytes=19_500_000):
    img = Image.fromarray(rgba, "RGBA")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, optimize=True)
    while out.stat().st_size > max_bytes:
        img = img.resize((round(img.width * 0.85), round(img.height * 0.85)), Image.LANCZOS)
        img.save(out, optimize=True)
    return img.size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("out")
    ap.add_argument("--method", required=True, choices=["threshold", "flood", *ML_MODELS])
    ap.add_argument("--max-edge", type=int, default=None)
    ap.add_argument("--keep", type=float, default=0.02, help="keep pieces at least this share of the biggest")
    ap.add_argument("--tol", type=float, default=None, help="flood tolerance in Lab units")
    args = ap.parse_args()
    rgba, src_size = cut(args.src, args.method, args.max_edge, args.keep, args.tol)
    size = save_png(rgba, args.out)
    print(f"{args.out}: {size[0]}x{size[1]} from {src_size[0]}x{src_size[1]}")


if __name__ == "__main__":
    sys.exit(main())
