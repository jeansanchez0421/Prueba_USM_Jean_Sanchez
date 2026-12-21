"""Pruebas de calidad sobre las capas Plata y Oro (requieren haber ejecutado el pipeline)
y pruebas unitarias de las reglas de normalización y seudonimización (no requieren datos)."""
import re

import pandas as pd
import pytest

from src.security import CAMPOS_PII, enmascarar_correo, enmascarar_nombre, enmascarar_telefono, hash_seudonimo
from src.silver import a_float_nota, normalizar_periodo

DIMENSIONES = {"dim_programa": ("sk_programa", "id_programa"), "dim_periodo": ("sk_periodo", "id_periodo"),
               "dim_asignatura": ("sk_asignatura", "id_asignatura"), "dim_docente": ("sk_docente", "id_docente"),
               "dim_estudiante": ("sk_estudiante", "estudiante_key")}
HECHOS = ["fact_matricula", "fact_calificacion"]


# ----------------------------------------------------------------- unitarias
@pytest.mark.parametrize("entrada,esperado", [
    ("2026-1", "2026-1"), ("2026 1", "2026-1"), ("2025-II", "2025-2"), ("2026-I", "2026-1"),
    (" 2025 2 ", "2025-2"), ("2026-3", None), ("abc", None), (None, None)])
def test_normalizar_periodo(entrada, esperado):
    assert normalizar_periodo(entrada) == esperado


@pytest.mark.parametrize("entrada,esperado", [
    (3.5, (3.5, False, False)), ("3,5", (3.5, True, False)), (None, (None, False, False)),
    ("", (None, False, False)), ("x", (None, False, True)), (4, (4.0, False, False))])
def test_a_float_nota(entrada, esperado):
    assert a_float_nota(entrada) == esperado


def test_seudonimo_determinista_y_dependiente_de_sal():
    a = hash_seudonimo("1017157061", "sal-de-prueba-123456", "documento")
    assert a == hash_seudonimo("1017157061", "sal-de-prueba-123456", "documento")
    assert a != hash_seudonimo("1017157061", "otra-sal-0000000000", "documento")
    assert a != hash_seudonimo("1017157061", "sal-de-prueba-123456", "id_estudiante")
    assert re.fullmatch(r"[0-9a-f]{64}", a) and "1017157061" not in a


def test_enmascaramientos():
    assert enmascarar_correo("est1@example.edu") == "e*****@example.edu"
    assert enmascarar_telefono("3001961529") == "********29"
    assert enmascarar_nombre("Fuentes Gómez") == "F*** G***"
    assert enmascarar_correo(None) is None


# ----------------------------------------------------------------- rangos
def test_notas_en_rango_oro(gold):
    f = gold("fact_calificacion")
    for c in ["corte1", "corte2", "corte3", "nota_final"]:
        v = f[c].dropna()
        assert v.between(0.0, 5.0).all(), f"{c} fuera de [0, 5]"


def test_aprobada_coherente_con_nota(gold):
    f = gold("fact_calificacion")
    con_nota = f[f["nota_final"].notna()]
    assert (con_nota["aprobada"].astype(bool) == (con_nota["nota_final"] >= 3.0)).all()
    assert f.loc[f["nota_final"].isna(), "aprobada"].isna().all()


def test_inasistencias_no_negativas(gold):
    assert (gold("fact_calificacion")["inasistencias"].dropna() >= 0).all()


def test_estados_validos(gold):
    assert set(gold("fact_matricula")["estado"]) <= {"Activa", "Retirada", "Cancelada"}
    est = gold("dim_estudiante")
    assert set(est.loc[est["sk_estudiante"] != -1, "estado"]) <= {"Activo", "Inactivo",
                                                                   "Pérdida de calidad de estudiante"}


def test_periodos_canonicos(gold):
    p = gold("dim_periodo")
    reales = p[p["sk_periodo"] != -1]
    assert reales["id_periodo"].str.fullmatch(r"\d{4}-[12]").all()
    assert reales["es_inferido"].any(), "Se esperaban periodos inferidos desde periodo_ingreso"


# ----------------------------------------------------------- duplicados Oro
@pytest.mark.parametrize("tabla", list(DIMENSIONES))
def test_dimensiones_sin_duplicados(gold, tabla):
    df = gold(tabla)
    sk, natural = DIMENSIONES[tabla]
    assert df[sk].is_unique, f"{tabla}.{sk} duplicada"
    assert df.loc[df[sk] != -1, natural].is_unique, f"{tabla}.{natural} duplicada"


@pytest.mark.parametrize("tabla", HECHOS)
def test_hechos_sin_duplicados(gold, tabla):
    df = gold(tabla)
    assert df["id_matricula"].is_unique
    assert not df.duplicated().any()


def test_sin_personas_duplicadas(gold):
    d = gold("dim_estudiante")
    assert d["documento_hash"].dropna().is_unique


# ------------------------------------------------- integridad referencial
@pytest.mark.parametrize("hecho", HECHOS)
def test_integridad_referencial_hechos(gold, hecho):
    f = gold(hecho)
    for dim, (sk, _) in DIMENSIONES.items():
        if sk in f.columns:
            huerfanos = set(f[sk]) - set(gold(dim)[sk])
            assert not huerfanos, f"{hecho}.{sk} sin padre en {dim}: {sorted(huerfanos)[:5]}"


def test_hechos_sin_miembro_desconocido(gold):
    """Las reglas de Plata garantizan FK válidas: ningún hecho debería caer en el miembro -1."""
    f = gold("fact_matricula")
    for sk in ["sk_estudiante", "sk_asignatura", "sk_programa", "sk_docente", "sk_periodo"]:
        assert (f[sk] != -1).all(), f"{sk} con miembro desconocido"


def test_calificacion_pertenece_a_matricula(gold):
    assert set(gold("fact_calificacion")["id_matricula"]) <= set(gold("fact_matricula")["id_matricula"])


def test_dimensiones_secundarias(gold):
    assert set(gold("dim_asignatura")["sk_programa"]) <= set(gold("dim_programa")["sk_programa"])
    est = gold("dim_estudiante")
    assert set(est["sk_programa"]) <= set(gold("dim_programa")["sk_programa"])
    assert set(est["sk_periodo_ingreso"]) <= set(gold("dim_periodo")["sk_periodo"])


# --------------------------------------------------------------- PII
def test_dim_estudiante_sin_columnas_pii(gold):
    cols = set(gold("dim_estudiante").columns)
    assert not cols & set(CAMPOS_PII), f"Columnas PII en claro: {cols & set(CAMPOS_PII)}"
    assert "id_estudiante" not in cols


def test_dim_estudiante_sin_valores_pii(gold, silver):
    dim = gold("dim_estudiante").astype(str)
    plata = silver("estudiantes")
    valores_oro = set(dim.values.ravel())
    for campo in ["numero_documento", "correo", "telefono", "nombres", "apellidos", "id_estudiante"]:
        pii = set(plata[campo].dropna().astype(str))
        fuga = pii & valores_oro
        assert not fuga, f"Valores de {campo} en claro en dim_estudiante: {list(fuga)[:3]}"
    fechas = set(plata["fecha_nacimiento"].dropna().astype(str))
    assert not fechas & valores_oro, "fecha_nacimiento exacta presente en Oro"


def test_dim_docente_sin_correo_ni_nombre(gold):
    assert not {"correo", "nombre"} & set(gold("dim_docente").columns)


# ------------------------------------- regresión de los hallazgos del EDA
def test_cuarentena_registra_hallazgos_del_eda(settings):
    ruta = settings.silver_dir / "calidad_resumen.csv"
    if not ruta.exists():
        pytest.skip("Ejecuta primero el pipeline")
    r = pd.read_csv(ruta)
    def n(tabla, regla):
        return int(r[(r.tabla == tabla) & (r.regla == regla)]["filas_afectadas"].sum())
    assert n("matriculas", "DUPLICADO_EXACTO") == 496
    assert n("matriculas", "ASIGNATURA_HUERFANA") == 60
    assert n("calificaciones", "NOTA_FUERA_DE_RANGO") == 89
    assert n("estudiantes", "DUPLICADO_PERSONA") == 60
    assert n("calificaciones", "NOTA_FALTANTE_REVISAR") + n("calificaciones", "SIN_NOTA_RETIRO_CANCELACION") \
        + n("calificaciones", "NOTA_PENDIENTE") == 120


def test_bandera_desercion_coherente(gold):
    """es_desertor = sin matrícula Activa en el último periodo observado (y con matrículas)."""
    est = gold("dim_estudiante")
    fm = gold("fact_matricula")
    per = gold("dim_periodo")
    ultimo = per.loc[per["sk_periodo"].isin(fm["sk_periodo"]), "orden"].max()
    sk_ultimo = per.loc[per["orden"] == ultimo, "sk_periodo"].iloc[0]
    activos = set(fm.loc[(fm["sk_periodo"] == sk_ultimo) & fm["es_activa"], "sk_estudiante"])
    con_mat = est[est["tiene_matriculas"].astype(bool)]
    esperado = ~con_mat["sk_estudiante"].isin(activos)
    assert (con_mat["es_desertor"].astype(bool) == esperado).all()
    assert not est.loc[~est["tiene_matriculas"].astype(bool), "es_desertor"].astype(bool).any()
