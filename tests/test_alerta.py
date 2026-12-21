"""Pruebas del prototipo de alerta temprana (sin datos reales)."""
import numpy as np

from src.alerta_temprana import RegresionLogistica, auc, metricas, split_estratificado


def test_auc_casos_extremos():
    y = np.array([0, 0, 1, 1])
    assert auc(y, np.array([0.1, 0.2, 0.8, 0.9])) == 1.0
    assert auc(y, np.array([0.9, 0.8, 0.2, 0.1])) == 0.0
    assert auc(y, np.array([0.5, 0.5, 0.5, 0.5])) == 0.5


def test_regresion_logistica_recupera_signo():
    rng = np.random.default_rng(0)
    x = rng.normal(size=(2000, 2))
    p = 1 / (1 + np.exp(-(0.5 + 1.5 * x[:, 0] - 1.0 * x[:, 1])))
    y = (rng.random(2000) < p).astype(int)
    m = RegresionLogistica().fit(x, y)
    assert m.coef_[1] > 1.0 and m.coef_[2] < -0.6
    assert auc(y, m.predict_proba(x)) > 0.75


def test_split_estratificado_conserva_proporcion():
    y = np.array([1] * 300 + [0] * 700)
    t = split_estratificado(y, 0.3, 42)
    assert t.sum() == 300 and y[t].mean() == 0.3


def test_metricas_matriz_confusion():
    m = metricas(np.array([1, 1, 0, 0]), np.array([1, 0, 1, 0]))
    assert (m["VP"], m["FP"], m["FN"], m["VN"]) == (1, 1, 1, 1) and m["precision"] == 0.5
