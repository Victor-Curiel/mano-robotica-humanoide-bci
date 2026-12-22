import matplotlib
import numpy as np
import pandas as pd
import pytest
import torch

matplotlib.use("Agg")

from src import config as cfg
from src.feature_extraction import (
    bandpower, burg_coefficients, burg_psd, extract_features, welch_psd, wavelet_energy,
)
from src.hardware import ESP32Interface, format_message
from src.model import BCINet, predict_proba, train_model
from src.utils import apply_zscore, fit_zscore, iqr_outlier_mask
from src.validation import compute_metrics, labels_for_times

FS = 1024.0


def ar2_signal(n=20000, seed=0):
    rng = np.random.default_rng(seed)
    e = rng.standard_normal(n)
    x = np.zeros(n)
    for i in range(2, n):
        x[i] = 1.5 * x[i - 1] - 0.75 * x[i - 2] + e[i]
    return x


def test_burg_recovers_ar_coefficients():
    a, var = burg_coefficients(ar2_signal(), 2)
    assert a[1] == pytest.approx(-1.5, abs=0.03)
    assert a[2] == pytest.approx(0.75, abs=0.03)
    assert var == pytest.approx(1.0, rel=0.05)


def test_burg_and_welch_agree_on_sinusoid_peak():
    t = np.arange(1024) / FS
    x = np.sin(2 * np.pi * 20 * t) + 0.1 * np.random.default_rng(1).standard_normal(1024)
    for psd in (welch_psd, burg_psd):
        f, p = psd(x, FS)
        assert abs(f[np.argmax(p)] - 20) < 2


def test_welch_power_matches_variance():
    x = np.random.default_rng(2).standard_normal(8192)
    f, p = welch_psd(x, FS)
    assert bandpower(p, f, (0, FS / 2)) == pytest.approx(x.var(), rel=0.1)


def test_wavelet_energy_positive_and_scale_quadratic():
    x = np.random.default_rng(3).standard_normal(1024)
    assert wavelet_energy(2 * x) == pytest.approx(4 * wavelet_energy(x))


def test_extract_features_shape_and_bad_input():
    x = np.random.default_rng(4).standard_normal((3, 1024)) * 10
    f = extract_features(x, FS)
    assert f.shape == (cfg.N_FEATURES,) and np.all(np.isfinite(f)) and np.all(f > 0)
    with pytest.raises(ValueError):
        extract_features(x[:2], FS)


def test_zscore_and_iqr():
    X = np.random.default_rng(5).standard_normal((100, 9))
    X[0, 0] = 100
    assert iqr_outlier_mask(X)[0]
    mu, sd = fit_zscore(X)
    Z = apply_zscore(X, mu, sd)
    assert np.allclose(Z.mean(0), 0, atol=1e-9) and np.allclose(Z.std(0), 1)


def test_model_trains_on_separable_data(tmp_path):
    rng = np.random.default_rng(6)
    X = np.vstack([rng.normal(m, 1, (80, 9)) for m in (-2, 0, 2)])
    y = np.repeat([0, 1, 2], 80)
    model, hist = train_model(X, y, {"max_epochs": 300})
    assert (predict_proba(model, X).argmax(1) == y).mean() > 0.9
    torch.save(model.state_dict(), tmp_path / "m.pth")
    m2 = BCINet()
    m2.load_state_dict(torch.load(tmp_path / "m.pth", weights_only=True))
    assert np.allclose(predict_proba(m2, X), predict_proba(model, X))


def test_message_format_matches_firmware_protocol():
    assert format_message(1, 0.87, 1.234) == "1,0.87,0,0.87,1.234\n"   # apretar
    assert format_message(2, 0.5, 2.0) == "0,0.50,1,0.50,2.000\n"       # estirar
    assert format_message(0, 0.9, 0.0) == "0,0.90,0,0.90,0.000\n"       # basal


def test_esp32_interface_with_fake_serial():
    class Fake:
        def __init__(self, *a, **k):
            self.buf, self.in_waiting, self.closed = [], 0, False
        def write(self, b): self.buf.append(b)
        def close(self): self.closed = True

    with ESP32Interface("FAKE", serial_factory=Fake) as esp:
        esp.send(0, 0.5, 2.0)
        ser = esp.ser
    assert ser.buf == [b"0,0.50,0,0.50,2.000\n"] and ser.closed
    with pytest.raises(RuntimeError):
        esp.send(1, 1, 1)


def test_validation_metrics():
    ev = pd.DataFrame({"t_start": [0, 4], "t_end": [4, 8], "clase": [0, 2]})
    truth = labels_for_times(np.arange(10.0), ev)
    assert list(truth[[0, 5, 9]]) == [0, 2, -1]
    m = compute_metrics(truth, [0, 0, 0, 0, 2, 2, 2, 0, 2, 2])
    assert m["n"] == 8 and m["accuracy"] == pytest.approx(7 / 8)
    assert m["recall"][0] == 1.0 and m["recall"][2] == pytest.approx(3 / 4) and np.isnan(m["recall"][1])


def test_segment_windows_only_full_windows_per_label():
    from src.cdt_to_set import segment_windows
    ev = pd.DataFrame({"onset_s": [0, 10], "duration_s": [3.5, 2], "label": ["basal", "estirar"]})
    w = list(segment_windows(ev, fs=100, n_times=1500, win_s=1, step_s=1))
    assert w == [(0, 0), (100, 0), (200, 0), (1000, 2), (1100, 2)]


def test_dropped_events_reports_short_and_out_of_range():
    from src.cdt_to_set import dropped_events, segment_windows
    ev = pd.DataFrame({"onset_s": [0, 5, 99], "duration_s": [0.6, 1.2, 2],
                       "label": ["apretar", "basal", "estirar"]})
    wins = list(segment_windows(ev, fs=100, n_times=1000, win_s=1, step_s=1))
    dropped = dropped_events(ev, fs=100, n_times=1000, win_s=1)
    assert wins == [(500, 0)]
    assert [d["label"] for d in dropped] == ["apretar", "estirar"]
    assert [d["motivo"] for d in dropped] == ["segmento_corto", "fuera_de_grabacion"]
    assert len(wins) + len(dropped) == len(ev)


def test_short_events_helper():
    from src.seleccionar_epocas import short_events
    ev = pd.DataFrame({"onset_s": [0, 5], "duration_s": [0.8, 1.0],
                       "label": ["apretar", "basal"]})
    assert short_events(ev, 1.0)["label"].tolist() == ["apretar"]


def test_parse_stimuli_and_basal(tmp_path):
    from src.seleccionar_epocas import basal_between, parse_stimuli
    p = tmp_path / "s.csv"
    pd.DataFrame({"Timestamp": ["10:00:20.000", "10:00:25.500"], "Tiempo_Exp": [0, 5.5],
                  "Estimulo": ["Circulo_Rojo_Der", "Cuadrado_Verde_Izq"],
                  "Duracion_Show": [0.5, 2.0]}).to_csv(p, index=False)
    a = parse_stimuli(p, "10:00:10")
    assert a.values.tolist() == [[10.0, 1.0, "apretar"], [15.5, 2.0, "estirar"]]
    assert parse_stimuli(p, "10:00:10", min_dur=0.5).values.tolist() == \
        [[10.0, 0.5, "apretar"], [15.5, 2.0, "estirar"]]
    assert basal_between(a).values.tolist() == [[11.5, 3.5, "basal"]]


def test_channel_mapping_and_folder_helpers(tmp_path):
    from src.preprocessing import (emg_envelope, resolve_recording, session_from_folder,
                                   subject_of_session)
    assert cfg.CHANNELS == ("PZ", "P8", "P4")
    d = tmp_path / "Arturo" / "arturoOjosAbiertos091126-1"
    d.mkdir(parents=True)
    assert session_from_folder(d / "Acquisition 01.cdt") == "arturo091126-1"
    assert subject_of_session("arturo091126-1") == "arturo"
    with pytest.raises(FileNotFoundError):
        resolve_recording(d)
    (d / "Acquisition 01.cdt").write_bytes(b"x")
    assert resolve_recording(d).name == "Acquisition 01.cdt"
    with pytest.raises(ValueError):
        resolve_recording(tmp_path / "x.txt") if (tmp_path / "x.txt").write_text("a") else None
    env = emg_envelope(np.r_[np.zeros(500), np.ones(500) * 5, np.zeros(500)], 1000)
    assert env[750] > 4 and env[100] < 0.1


def test_viewer_helpers():
    from src.seleccionar_epocas import clamp_window, minmax_decimate, zoom_window
    t = np.arange(100000) / 1000.0
    y = np.zeros(100000)
    y[54321] = 9.0
    td, yd = minmax_decimate(t, y, 1000)
    assert len(yd) <= 1000 and yd.max() == 9.0
    assert clamp_window(-5, 10, 100) == (0.0, 10.0)
    assert clamp_window(95, 10, 100) == (90.0, 10.0)
    t0, w = zoom_window(0, 100, 100, 0.5, center=50)
    assert w == 50 and 0 <= t0 <= 50
    assert zoom_window(0, 100, 100, 2.0)[1] == 100


def test_session_from_epoch_file():
    from src.plot_scatter import session_from_epoch_file
    assert session_from_epoch_file("AP_marco031126-1_Filter.set") == "marco031126-1"
    assert session_from_epoch_file("ES_marco031126-2_Filter.set") == "marco031126-2"


def test_pca_and_centroid_cv():
    from src.plot_scatter import nearest_centroid_cv, pca_2d
    rng = np.random.default_rng(1)
    X = np.vstack([rng.normal(0, 0.2, (20, 9)), rng.normal(2, 0.2, (20, 9))])
    scores, ratio = pca_2d(X)
    assert scores.shape == (40, 2)
    assert ratio[0] > 0.9 and abs(ratio.sum() - 1.0) < 1e-9
    labels = np.array(["a"] * 20 + ["b"] * 20)
    assert nearest_centroid_cv(X, labels) > 0.95


def test_plot_dispersion_smoke(tmp_path):
    from src.plot_scatter import plot_dispersion
    rng = np.random.default_rng(2)
    rows = []
    for ses in ("marco031126-1", "marco031126-2"):
        for lab in (1, 2):
            for _ in range(5):
                rows.append({
                    "features": rng.normal(lab, 1, 9),
                    "label": lab,
                    "session": ses,
                    "serial": rng.normal(0, 1, (3, 256)),
                    "fs": 1024.0,
                })
    out = tmp_path / "nube.png"
    res = plot_dispersion(rows, out, show=False, por_clase=True)
    assert out.exists() and res["counts"] == {"marco031126-1": 10, "marco031126-2": 10}
