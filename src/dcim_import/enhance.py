"""Amélioration des photos et vidéos d'un appareil ancien : niveaux, saturation, désembuage, netteté.

Aucun traitement n'est propre à la stéréo : l'image est traitée comme une image ordinaire. Seule la géométrie des
pixels est connue (un format demi-largeur « .3D.HSBS » est deux fois plus fin en largeur) pour que le noyau de flou
supposé de l'objectif soit rond une fois l'image affichée.

Les étapes sont les mêmes pour les photos (numpy) et les vidéos (filtres ffmpeg). Les valeurs qui dépendent du
contenu (point noir, point blanc) sont estimées une fois : sur l'image pour une photo, sur quelques images
réparties dans la durée pour une vidéo (pas de variation d'une image à l'autre, donc pas de scintillement).

Étapes, dans l'ordre :
  1. levels      : point noir / point blanc (centiles de la luminance), étirement linéaire ;
  2. saturation  : chroma × amount autour de la luminance Rec. 601, atténuée dans les hautes lumières ;
  3. deconvolve  : désembuage par Richardson-Lucy (photos seulement), noyau gaussien ;
  4. sharpen     : masque flou sur la luminance, avec un seuil pour ne pas renforcer le bruit.

Dépendances : numpy (et scipy si présent, plus rapide pour la déconvolution). Pillow lit/écrit les images.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

Progress = Callable[[float, str], None]


@dataclass(frozen=True)
class Recipe:
    low: float = 0.005            # centile du point noir
    high: float = 0.998           # centile du point blanc
    max_black: float = 0.2        # le point noir ne dépasse pas cette fraction de 255
    min_white: float = 0.7        # le point blanc ne descend pas sous cette fraction de 255
    saturation: float = 1.25
    deconvolve: bool = True       # photos seulement
    deconv_sigma: float = 1.2     # flou supposé de l'objectif, en pixels affichés
    deconv_iterations: int = 8
    sharpen_radius: float = 1.6   # pixels affichés
    sharpen_amount: float = 0.8
    sharpen_threshold: float = 0.015


@dataclass(frozen=True)
class Params:
    """Valeurs estimées à partir du contenu."""
    black: float = 0.0
    white: float = 255.0


@dataclass(frozen=True)
class Geometry:
    """Fraction de la résolution réelle conservée dans chaque axe (0,5 en largeur pour un format demi-largeur)."""
    density: tuple[float, float] = (1.0, 1.0)  # (x, y)

    @staticmethod
    def from_suffix(suffix: str | None) -> "Geometry":
        s = (suffix or "").upper().lstrip(".")
        if s.startswith("3D.H") and s.endswith("SBS"):
            return Geometry((0.5, 1.0))
        if s.startswith("3D.H") and s.endswith("TAB"):
            return Geometry((1.0, 0.5))
        return Geometry()


def luma(a: np.ndarray) -> np.ndarray:
    return 0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]


# ------------------------------------------------------------------ estimation

def estimate(images: list[np.ndarray], recipe: Recipe = Recipe()) -> Params:
    """Point noir et point blanc à partir d'images RGB uint8 (une photo, ou des images réparties dans une vidéo)."""
    hist = np.zeros(256, dtype=np.int64)
    for img in images:
        y = luma(img[::2, ::2].astype(np.float32)).astype(np.int64).clip(0, 255)
        hist += np.bincount(y.ravel(), minlength=256)
    total = int(hist.sum())
    cum = np.cumsum(hist)
    black = int(np.argmax(cum > total * recipe.low))
    white = int(np.argmax(cum >= total * recipe.high))
    black = min(black, recipe.max_black * 255)
    white = max(white, recipe.min_white * 255, black + 40)
    return Params(float(black), float(white))


# ------------------------------------------------------------------ photos

def _gauss_kernel(sigma_y: float, sigma_x: float) -> np.ndarray:
    ry = max(1, int(math.ceil(3 * sigma_y)))
    rx = max(1, int(math.ceil(3 * sigma_x)))
    gy = np.exp(-0.5 * (np.arange(-ry, ry + 1) / max(sigma_y, 1e-3)) ** 2)
    gx = np.exp(-0.5 * (np.arange(-rx, rx + 1) / max(sigma_x, 1e-3)) ** 2)
    k = np.outer(gy, gx).astype(np.float32)
    return k / k.sum()


def _fast_len(n: int) -> int:
    """Plus petit entier >= n de la forme 2^a·3^b·5^c (FFT rapide)."""
    while True:
        m = n
        for p in (2, 3, 5):
            while m % p == 0:
                m //= p
        if m == 1:
            return n
        n += 1


def _rfft2(a, s):
    try:
        from scipy import fft as sfft  # type: ignore
        return sfft.rfft2(a, s=s, workers=-1), lambda f: sfft.irfft2(f, s=s, workers=-1)
    except ImportError:
        return np.fft.rfft2(a, s=s), lambda f: np.fft.irfft2(f, s=s)


def blur(plane: np.ndarray, sigma_y: float, sigma_x: float) -> np.ndarray:
    """Flou gaussien (bords réfléchis) par FFT, noyau séparable anisotrope."""
    k = _gauss_kernel(sigma_y, sigma_x)
    ky, kx = k.shape[0] // 2, k.shape[1] // 2
    pad = np.pad(plane, ((ky, ky), (kx, kx)), mode="reflect")
    shape = (_fast_len(pad.shape[0] + k.shape[0]), _fast_len(pad.shape[1] + k.shape[1]))
    fa, _ = _rfft2(pad.astype(np.float32), shape)
    fk, inv = _rfft2(k, shape)
    out = inv(fa * fk).astype(np.float32)
    return out[2 * ky:2 * ky + plane.shape[0], 2 * kx:2 * kx + plane.shape[1]]


def richardson_lucy(plane: np.ndarray, sigma_y: float, sigma_x: float, iterations: int,
                    progress: Callable[[int], None] | None = None) -> np.ndarray:
    """Déconvolution de Richardson-Lucy d'un plan 0–255 (noyau gaussien symétrique : même noyau aller et retour)."""
    y = np.clip(plane, 1.0, 255.0).astype(np.float32)
    u = y.copy()
    for i in range(iterations):
        est = np.maximum(blur(u, sigma_y, sigma_x), 1e-3)
        u = np.clip(u * blur(y / est, sigma_y, sigma_x), 0.0, 255.0)
        if progress:
            progress(i + 1)
    return u


def apply_photo(rgb: np.ndarray, geometry: Geometry, params: Params, recipe: Recipe = Recipe(),
                progress: Progress | None = None) -> np.ndarray:
    """Applique la recette à une image RGB uint8 (hauteur, largeur, 3) et renvoie une nouvelle image uint8."""
    say = progress or (lambda f, s: None)
    x = rgb.astype(np.float32)

    say(0.05, "niveaux")
    if params.black > 0 or params.white < 255:
        np.clip((x - params.black) * (255.0 / (params.white - params.black)), 0, 255, out=x)

    say(0.15, "saturation")
    if recipe.saturation != 1.0:
        y = luma(x)[..., None]
        t = np.clip((y - 217.0) / 38.0, 0, 1)
        m = 1 + (recipe.saturation - 1) * (1 - t * t * (3 - 2 * t))
        x = np.clip(y + (x - y) * m, 0, 255)

    dx, dy = geometry.density
    yv = luma(x).astype(np.float32)
    if recipe.deconvolve:
        def tick(n):
            say(0.2 + 0.7 * n / recipe.deconv_iterations, "désembuage")
        sharp = richardson_lucy(yv, recipe.deconv_sigma * dy, recipe.deconv_sigma * dx, recipe.deconv_iterations, tick)
        x = np.clip(x + (sharp - yv)[..., None], 0, 255)
        yv = sharp
    if recipe.sharpen_amount > 0:
        say(0.92, "netteté")
        diff = yv - blur(yv, recipe.sharpen_radius * dy, recipe.sharpen_radius * dx)
        thr = recipe.sharpen_threshold * 255
        x = np.clip(x + (np.maximum(np.abs(diff) - thr, 0) * np.sign(diff) * recipe.sharpen_amount)[..., None], 0, 255)
    return np.clip(x + 0.5, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------ vidéos (ffmpeg)

def ffmpeg_filter(geometry: Geometry, params: Params, recipe: Recipe = Recipe()) -> str:
    """Filtres ffmpeg équivalents (sans désembuage), à placer après `-vf`."""
    def fmt(v: float) -> str:
        return f"{v:.4f}".rstrip("0").rstrip(".")

    black, white = params.black / 255, params.white / 255
    parts = ["format=gbrp"]
    if black > 0 or white < 1:
        parts.append(f"colorlevels=rimin={fmt(black)}:gimin={fmt(black)}:bimin={fmt(black)}"
                     f":rimax={fmt(white)}:gimax={fmt(white)}:bimax={fmt(white)}")
    parts.append("format=yuv444p")
    if recipe.saturation != 1.0:
        parts.append(f"eq=saturation={fmt(recipe.saturation)}")
    if recipe.sharpen_amount > 0:
        def msize(sigma: float) -> int:  # noyau impair 3–23
            return int(min(23, max(3, 2 * round(1.5 * sigma) + 1)))
        dx, dy = geometry.density
        parts.append(f"unsharp=lx={msize(recipe.sharpen_radius * dx)}:ly={msize(recipe.sharpen_radius * dy)}"
                     f":la={fmt(recipe.sharpen_amount)}:cx=3:cy=3:ca=0")
    parts.append("format=yuv420p")
    return ",".join(parts)
