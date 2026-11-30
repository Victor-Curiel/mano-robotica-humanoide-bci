"""Graficacion rapida de epocas para comparar sesiones (dispersion tipo nube).

Carga los .set de datos/epocas, extrae las 9 caracteristicas por epoca y dibuja:
  - PCA 2D (color = sesion, forma = clase)
  - dispersion de cada caracteristica por sesion
  - forma de onda media +/- desviacion por canal y sesion

Uso:
  python -m src.plot_scatter
  python -m src.plot_scatter --por-clase --no-show
  python -m src.plot_scatter --epocas datos/epocas --out resultados/nube.png
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np

from . import config as cfg
from .feature_extraction import extract_features, is_valid_window
from .preprocessing import load_set_epochs

FEATURE_NAMES = tuple(
    f"{metodo} {canal}"
    for metodo in ("Welch", "Burg", "Wavelet")
    for canal in cfg.CHANNELS
)
MARKERS = {0: "^", 1: "o", 2: "s"}
SESSION_RE = re.compile(r"([A-Za-z]+\d{6}-\d+)")


def session_from_epoch_file(path: str | Path) -> str:
    """'AP_marco031126-1_Filter.set' -> 'marco031126-1' (conserva el indice de sesion)."""
    m = SESSION_RE.search(Path(path).name)
    return m.group(1).lower() if m else Path(path).stem.lower()


def load_epochs(dirs: dict[int, Path] | None = None) -> list[dict]:
    """Lista de epocas con features, clase, sesion y serial para graficar."""
    dirs = dirs or cfg.DATA_DIRS
    rows: list[dict] = []
    for label, folder in sorted(dirs.items()):
        folder = Path(folder)
        for f in sorted(folder.glob("*.set")):
            data, fs = load_set_epochs(f)
            for epoch in data:
                if not is_valid_window(epoch):
                    continue
                rows.append({
                    "features": extract_features(epoch, fs),
                    "label": label,
                    "session": session_from_epoch_file(f),
                    "serial": epoch,
                    "fs": fs,
                })
    return rows


def zscore_columns(X: np.ndarray) -> np.ndarray:
    mu = X.mean(axis=0)
    sd = X.std(axis=0)
    sd = np.where(sd < 1e-12, 1.0, sd)
    return (X - mu) / sd


def pca_2d(X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Proyecta X (ya centrada o no) en 2 componentes. Devuelve (scores [n,2], var explicada)."""
    Xc = np.asarray(X, dtype=float)
    Xc = Xc - Xc.mean(axis=0)
    u, s, _ = np.linalg.svd(Xc, full_matrices=False)
    scores = u * s
    var = s ** 2
    ratio = var / var.sum() if var.sum() > 0 else np.zeros_like(var)
    out = np.zeros((Xc.shape[0], 2))
    out[:, :min(2, scores.shape[1])] = scores[:, :min(2, scores.shape[1])]
    return out, ratio


def nearest_centroid_cv(X: np.ndarray, labels: np.ndarray) -> float:
    """Precision dejando una muestra fuera con clasificador de centroide mas cercano."""
    X = np.asarray(X, dtype=float)
    labels = np.asarray(labels)
    classes = np.unique(labels)
    if len(classes) < 2 or len(X) < 3:
        return float("nan")
    correct = 0
    for i in range(len(X)):
        mask = np.arange(len(X)) != i
        best, best_d = None, np.inf
        for c in classes:
            m = mask & (labels == c)
            if not m.any():
                continue
            d = np.linalg.norm(X[i] - X[m].mean(axis=0))
            if d < best_d:
                best, best_d = c, d
        correct += int(best == labels[i])
    return correct / len(X)


def _session_colors(sessions: list[str]) -> dict[str, tuple]:
    palette = ("tab:blue", "tab:orange", "tab:green", "tab:purple", "tab:brown")
    return {s: palette[i % len(palette)] for i, s in enumerate(sessions)}


def plot_dispersion(rows: list[dict], out: Path, show: bool = True, por_clase: bool = False) -> dict:
    import matplotlib.pyplot as plt

    if not rows:
        raise SystemExit("ERROR: no hay epocas validas en las carpetas indicadas")

    X = np.array([r["features"] for r in rows])
    y = np.array([r["label"] for r in rows])
    ses = np.array([r["session"] for r in rows])
    sessions = sorted(set(ses))
    colors = _session_colors(sessions)
    Z = zscore_columns(X)

    scores, ratio = pca_2d(Z)
    dist = float("nan")
    if len(sessions) == 2:
        c0 = Z[ses == sessions[0]].mean(axis=0)
        c1 = Z[ses == sessions[1]].mean(axis=0)
        dist = float(np.linalg.norm(c0 - c1))
    acc = nearest_centroid_cv(Z, ses)

    fig = plt.figure(figsize=(15, 13))
    gs = fig.add_gridspec(3, 3, height_ratios=[1.35, 1.0, 1.0], hspace=0.55, wspace=0.3)

    ax = fig.add_subplot(gs[0, :])
    rng = np.random.default_rng(0)
    for s in sessions:
        for lab in sorted(set(y[ses == s])):
            m = (ses == s) & (y == lab)
            ax.scatter(scores[m, 0], scores[m, 1], c=colors[s], marker=MARKERS.get(lab, "o"),
                       edgecolor="k", linewidth=0.3, s=45, alpha=0.85,
                       label=f"{s} | {cfg.CLASS_NAMES[lab]} ({int(m.sum())})")
        ax.scatter(scores[ses == s, 0].mean(), scores[ses == s, 1].mean(), marker="X", s=230,
                   c=colors[s], edgecolor="k", linewidth=1.2, label=f"centroide {s}")
    ax.axhline(0, color="gray", lw=0.5, ls=":")
    ax.axvline(0, color="gray", lw=0.5, ls=":")
    ax.set_xlabel(f"PC1 ({ratio[0] * 100:.1f} % var)")
    ax.set_ylabel(f"PC2 ({ratio[1] * 100:.1f} % var)" if len(ratio) > 1 else "PC2")
    ax.set_title("PCA 2D de las 9 caracteristicas (color = sesion, forma = clase)")
    ax.legend(fontsize=7, ncol=2, loc="best")

    gs_feat = gs[1, :].subgridspec(3, 3, hspace=0.65, wspace=0.35)
    for k, name in enumerate(FEATURE_NAMES):
        ax = fig.add_subplot(gs_feat[k // 3, k % 3])
        for j, s in enumerate(sessions):
            m = ses == s
            xs = j + rng.uniform(-0.12, 0.12, int(m.sum()))
            ax.scatter(xs, X[m, k], c=colors[s], s=12, alpha=0.75, edgecolor="none")
            ax.plot([j - 0.28, j + 0.28], [np.median(X[m, k])] * 2, color="k", lw=1.3)
        ax.set_xticks(range(len(sessions)), sessions, fontsize=6, rotation=20)
        ax.tick_params(axis="y", labelsize=6)
        ax.set_title(name, fontsize=7)

    gs_wave = gs[2, :].subgridspec(1, 3, wspace=0.25)
    t = None
    for ch in range(3):
        ax = fig.add_subplot(gs_wave[0, ch])
        groups: dict[tuple, list[np.ndarray]] = {}
        for r in rows:
            key = (r["session"], r["label"]) if por_clase else (r["session"],)
            groups.setdefault(key, []).append(r["serial"][ch])
        for key, arr in sorted(groups.items()):
            stack = np.array(arr)
            if t is None:
                n = stack.shape[1]
                t = np.arange(n) / rows[0]["fs"]
            mean, std = stack.mean(axis=0), stack.std(axis=0)
            s = key[0]
            ls = "-" if (len(key) == 1 or key[1] == 1) else "--"
            lbl = " ".join([s] + ([cfg.CLASS_NAMES[key[1]]] if len(key) > 1 else []))
            ax.plot(t, mean, color=colors[s], ls=ls, lw=1.0, label=lbl)
            ax.fill_between(t, mean - std, mean + std, color=colors[s], alpha=0.12)
        ax.set_title(cfg.CHANNELS[ch], fontsize=9)
        ax.set_xlabel("s", fontsize=7)
        ax.tick_params(labelsize=6)
    fig.axes[-3].legend(fontsize=6, loc="upper right")

    counts = {s: int((ses == s).sum()) for s in sessions}
    fig.suptitle(
        f"Sesiones: {counts} | n={len(rows)} | dist. centroides (z)={dist:.2f} | "
        f"centroide LOO={acc:.2%}" if not np.isnan(acc) else f"Sesiones: {counts} | n={len(rows)}",
        fontsize=11,
    )
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150)
    print(f"Guardado: {out}")
    print(f"Conteo por sesion: {counts}")
    print(f"Distancia entre centroides (z): {dist:.3f}")
    print(f"Precision centroide mas cercano (LOO, sesion): {acc:.2%}")
    if show:
        plt.show()
    else:
        plt.close(fig)
    return {"dist": dist, "acc": acc, "counts": counts, "out": str(out)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--epocas", type=Path, default=cfg.EPOCHS_DIR, help="carpeta raiz de epocas")
    ap.add_argument("--out", type=Path, default=cfg.RESULTS_DIR / "dispersion_sesion1_vs_sesion2.png")
    ap.add_argument("--por-clase", action="store_true", help="separar las ondas por clase")
    ap.add_argument("--no-show", action="store_true", help="solo guardar la imagen")
    a = ap.parse_args()

    if a.epocas == cfg.EPOCHS_DIR:
        dirs = cfg.DATA_DIRS
    else:
        dirs = {i: a.epocas / name for i, name in enumerate(cfg.CLASS_NAMES)}
    rows = load_epochs(dirs)
    plot_dispersion(rows, a.out, show=not a.no_show, por_clase=a.por_clase)


if __name__ == "__main__":
    main()
