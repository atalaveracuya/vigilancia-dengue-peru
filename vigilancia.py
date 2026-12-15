# -*- coding: utf-8 -*-
"""
Pipeline: descargar -> extraer -> cargar en BD -> validar.

Fuente: CDC-MINSA, Sala situacional diaria (tablero público, app Shiny).
Solo se usan datos agregados públicos. No se procesan datos personales.
"""
import datetime as dt
import hashlib
import json
import logging
import re
import sqlite3
import unicodedata

import pandas as pd

import config as C

log = logging.getLogger("vigilancia")


# =============================================================================
# Utilidades
# =============================================================================
def configurar_log():
    C.DIR_LOG.mkdir(parents=True, exist_ok=True)
    archivo = C.DIR_LOG / f"vigilancia_{dt.date.today():%Y%m%d}.log"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s",
                        handlers=[logging.FileHandler(archivo, encoding="utf-8"), logging.StreamHandler()],
                        force=True)
    return archivo


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def norm_dep(nombre):
    """Mayúsculas, sin tildes ni asteriscos (los **** del CDC son notas al pie)."""
    s = str(nombre).replace("*", "").strip().upper()
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def suprimir(v, umbral=C.UMBRAL_CELDA):
    """Regla de publicación: 1..umbral-1 -> '<10'. 0 se muestra como 0."""
    if v is None or pd.isna(v):
        return "-"
    v = int(v)
    return f"<{umbral}" if 0 < v < umbral else f"{v:,}".replace(",", " ")


# =============================================================================
# 1. Descarga: abre el tablero con un navegador y pulsa "Descargar Excel"
# =============================================================================
def descargar(enfermedad):
    """Guarda los Excel oficiales + la serie nacional en data/raw/<fecha_hora>/<enfermedad>/."""
    from playwright.sync_api import sync_playwright

    destino = C.DIR_RAW / f"{dt.datetime.now():%Y-%m-%d_%H%M}" / enfermedad
    destino.mkdir(parents=True, exist_ok=True)
    url = C.URL_SALA_DIARIA.format(enf=enfermedad)
    for intento in range(1, C.REINTENTOS + 1):
        try:
            with sync_playwright() as pw:
                nav = pw.chromium.launch(executable_path=C.CHROMIUM_PATH) if C.CHROMIUM_PATH else pw.chromium.launch()
                pag = nav.new_context(accept_downloads=True, viewport={"width": 1500, "height": 1100}).new_page()
                pag.goto(url, timeout=180_000)
                pag.wait_for_timeout(C.ESPERA_CARGA_S * 1000)
                corte = pag.locator("text=/Corte diario/").first.inner_text(timeout=60_000)
                fecha = re.search(r"(\d{2}-\d{2}-\d{4})", corte).group(1)
                # Serie nacional semanal (gráfico ECharts de la pestaña Tendencias)
                serie = pag.evaluate("""() => {
                    const el = document.getElementById('tab-fig_tendencia');
                    const i = el && window.echarts ? echarts.getInstanceByDom(el) : null;
                    if (!i) return null; const o = i.getOption();
                    return {titulo: (o.title||[]).map(t=>t.text).join(' '),
                            series: (o.series||[]).map(s=>({nombre:s.name, datos:(s.data||[]).map(d=>d.value||d)}))};
                }""")
                (destino / "serie_nacional.json").write_text(json.dumps(serie, ensure_ascii=False), encoding="utf-8")
                archivos = {}
                for pestana, (id_boton, nombre) in C.DESCARGAS.items():
                    pag.locator(f'a.nav-link:has-text("{pestana}")').first.click()
                    pag.wait_for_timeout(15_000)
                    with pag.expect_download(timeout=120_000) as d:
                        pag.locator(f"#{id_boton}").click()
                    ruta = destino / nombre
                    d.value.save_as(ruta)
                    if ruta.read_bytes()[:2] != b"PK":     # un .xlsx es un ZIP: debe empezar con 'PK'
                        raise IOError(f"{nombre} no es un Excel válido (¿la pestaña no cargó?)")
                    archivos[nombre] = sha256(ruta)
                nav.close()
            manifiesto = {"enfermedad": enfermedad, "url": url, "fecha_corte": fecha,
                          "descargado_en": dt.datetime.now().isoformat(timespec="seconds"),
                          "sha256": archivos, "version_script": C.VERSION}
            (destino / "manifiesto.json").write_text(json.dumps(manifiesto, indent=2, ensure_ascii=False), encoding="utf-8")
            log.info("Descargado %s, corte %s -> %s", enfermedad, fecha, destino)
            return destino
        except Exception as e:  # noqa: BLE001
            log.warning("Descarga %s intento %d/%d falló: %s", enfermedad, intento, C.REINTENTOS, e)
    raise RuntimeError(f"No se pudo descargar {enfermedad}: revise si el tablero cambió")


# =============================================================================
# 2. Extracción
# =============================================================================
def extraer(carpeta):
    """Lee los archivos de una descarga y devuelve DataFrames normalizados."""
    man = json.loads((carpeta / "manifiesto.json").read_text(encoding="utf-8"))
    fecha_corte = dt.datetime.strptime(man["fecha_corte"], "%d-%m-%Y").date().isoformat()
    D = {"meta": {**man, "fecha_corte": fecha_corte, "carpeta": str(carpeta)}}

    # --- Serie nacional semanal ---
    serie = json.loads((carpeta / "serie_nacional.json").read_text(encoding="utf-8"))
    filas = []
    for s in (serie or {}).get("series", []):
        anio = int(s["nombre"][:4])
        tipo = "confirmado" if "Conf" in s["nombre"] else "probable" if "Prob" in s["nombre"] else "total"
        for se, v in s["datos"]:
            v = pd.to_numeric(str(v).strip(), errors="coerce")
            if pd.notna(v):
                filas.append((anio, int(se), tipo, int(v)))
    D["nacional_semanal"] = pd.DataFrame(filas, columns=["anio", "semana", "tipo", "casos"])

    # --- Indicadores por departamento ---
    r = pd.read_excel(carpeta / "departamentos.xlsx")
    ren = {"DIRIS/GERESA/DIRESA": "departamento", "Confirmados": "confirmados", "Probables": "probables",
           "Total de casos": "casos", "Incidencia x 100 mil": "incidencia", "Total de hospitalizados": "hospitalizados",
           "En investigación": "fall_investigacion", "Relacionados a dengue": "fall_confirmados",
           "Total de fallecidos": "fallecidos", "Letalidad (%)": "letalidad"}
    faltan = {"DIRIS/GERESA/DIRESA", "Total de casos", "Incidencia x 100 mil", "Total de fallecidos"} - set(r.columns)
    if faltan:
        raise ValueError(f"Cambió la tabla de departamentos; faltan columnas {faltan}")
    r = r.rename(columns=ren)
    for c in ren.values():
        if c not in r.columns:
            r[c] = None
    r["departamento"] = r["departamento"].map(norm_dep)
    r["poblacion"] = (r["casos"] / r["incidencia"] * 1e5).where(r["incidencia"] > 0).round()
    D["depto_resumen"] = r[list(ren.values()) + ["poblacion"]]

    # --- Matriz departamento x semana (año en curso) ---
    m = pd.read_excel(carpeta / "matriz_casos_semana.xlsx")
    m = m[m["Departamento"].astype(str).str.upper() != "TOTAL"].drop(columns=["Total"], errors="ignore")
    m = m.melt(id_vars="Departamento", var_name="semana", value_name="casos")
    m["departamento"] = m.pop("Departamento").map(norm_dep)
    m["anio"] = int(fecha_corte[:4])
    m["semana"] = m["semana"].astype(int)
    D["depto_semanal"] = m[["departamento", "anio", "semana", "casos"]]

    # --- Curso de vida y sexo (nacional) ---
    e = pd.read_excel(carpeta / "curso_vida_sexo.xlsx").rename(columns={
        "Dimensión": "dimension", "Categoría": "categoria", "Confirmados": "confirmados",
        "Probables": "probables", "Total": "casos"})
    D["curso_vida_sexo"] = e[["dimension", "categoria", "confirmados", "probables", "casos"]]
    log.info("Extraído %s corte %s: %s", man["enfermedad"], fecha_corte,
             {k: len(v) for k, v in D.items() if isinstance(v, pd.DataFrame)})
    return D


# =============================================================================
# 3. Base de datos SQLite (un archivo; se abre en Spyder, Excel/Power BI vía ODBC, DBeaver)
# =============================================================================
ESQUEMA = """
CREATE TABLE IF NOT EXISTS corte (
    enfermedad TEXT, fecha_corte TEXT, fuente TEXT, carpeta_raw TEXT, sha256 TEXT,
    procesado_en TEXT, version_script TEXT, validado INTEGER, revisado_por TEXT,
    PRIMARY KEY (enfermedad, fecha_corte));
CREATE TABLE IF NOT EXISTS nacional_semanal (
    enfermedad TEXT, fecha_corte TEXT, anio INT, semana INT, tipo TEXT, casos INT,
    PRIMARY KEY (enfermedad, fecha_corte, anio, semana, tipo));
CREATE TABLE IF NOT EXISTS depto_semanal (
    enfermedad TEXT, fecha_corte TEXT, departamento TEXT, anio INT, semana INT, casos INT,
    PRIMARY KEY (enfermedad, fecha_corte, departamento, anio, semana));
CREATE TABLE IF NOT EXISTS depto_resumen (
    enfermedad TEXT, fecha_corte TEXT, departamento TEXT, confirmados INT, probables INT, casos INT,
    incidencia REAL, hospitalizados INT, fall_investigacion INT, fall_confirmados INT, fallecidos INT,
    letalidad REAL, poblacion REAL, PRIMARY KEY (enfermedad, fecha_corte, departamento));
CREATE TABLE IF NOT EXISTS curso_vida_sexo (
    enfermedad TEXT, fecha_corte TEXT, dimension TEXT, categoria TEXT, confirmados INT, probables INT, casos INT,
    PRIMARY KEY (enfermedad, fecha_corte, dimension, categoria));
CREATE TABLE IF NOT EXISTS validacion (
    enfermedad TEXT, fecha_corte TEXT, prueba TEXT, resultado TEXT, detalle TEXT);
"""
TABLAS = ["nacional_semanal", "depto_semanal", "depto_resumen", "curso_vida_sexo"]


def conectar():
    C.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(C.DB_PATH)
    con.executescript(ESQUEMA + ESQUEMA_CRUCE)
    return con


def cargar_bd(D):
    """Carga idempotente: si el corte ya existe, se reemplaza (nunca se duplica)."""
    enf, fc = D["meta"]["enfermedad"], D["meta"]["fecha_corte"]
    with conectar() as con:
        for t in TABLAS:
            con.execute(f"DELETE FROM {t} WHERE enfermedad=? AND fecha_corte=?", (enf, fc))
            df = D[t].copy()
            df.insert(0, "fecha_corte", fc)
            df.insert(0, "enfermedad", enf)
            df.to_sql(t, con, if_exists="append", index=False)
        con.execute("INSERT OR REPLACE INTO corte VALUES (?,?,?,?,?,?,?,?,?)",
                    (enf, fc, D["meta"]["url"], D["meta"]["carpeta"], json.dumps(D["meta"]["sha256"]),
                     dt.datetime.now().isoformat(timespec="seconds"), C.VERSION, 0, None))
    log.info("Cargado %s %s en %s", enf, fc, C.DB_PATH)
    return fc


# =============================================================================
# 4. Validación automática (la revisión humana se registra aparte)
# =============================================================================
def validar(enf, fc):
    res = []

    def chk(prueba, cond, detalle=""):
        res.append((enf, fc, prueba, "OK" if cond else "FALLA", str(detalle)))

    with conectar() as con:
        q = lambda s, p=(enf, fc): pd.read_sql(s, con, params=p)  # noqa: E731
        r = q("SELECT * FROM depto_resumen WHERE enfermedad=? AND fecha_corte=?")
        tot = r[r.departamento == "TOTAL"].iloc[0]
        dep = r[r.departamento != "TOTAL"]
        chk("suma_departamentos=total", dep.casos.sum() == tot.casos, f"{dep.casos.sum()} vs {tot.casos}")
        chk("confirmados+probables=casos", bool((r.confirmados + r.probables == r.casos).all()))
        chk("fallecidos_suma", dep.fallecidos.sum() == tot.fallecidos, f"{dep.fallecidos.sum()} vs {tot.fallecidos}")
        m = q("SELECT SUM(casos) s FROM depto_semanal WHERE enfermedad=? AND fecha_corte=?").s.iloc[0]
        chk("matriz_semanal=total", m == tot.casos, f"{m} vs {tot.casos}")
        anio = int(fc[:4])
        n = q("SELECT SUM(casos) s FROM nacional_semanal WHERE enfermedad=? AND fecha_corte=? AND anio=?",
              (enf, fc, anio)).s.iloc[0]
        chk("serie_nacional=total", n == tot.casos, f"{n} vs {tot.casos}")
        cv = q("SELECT SUM(casos) s FROM curso_vida_sexo WHERE enfermedad=? AND fecha_corte=? AND dimension='Sexo'").s.iloc[0]
        chk("sexo=total", cv == tot.casos, f"{cv} vs {tot.casos}")
        chk("sin_negativos", bool((r[["casos", "fallecidos"]] >= 0).all().all()))
        prev = q("SELECT MAX(fecha_corte) f FROM corte WHERE enfermedad=? AND fecha_corte<?").f.iloc[0]
        if prev:
            p = q("SELECT casos FROM depto_resumen WHERE enfermedad=? AND fecha_corte=? AND departamento='TOTAL'",
                  (enf, prev)).casos.iloc[0]
            chk("acumulado_no_disminuye", tot.casos >= p, f"{prev}: {p} -> {tot.casos}")
        con.execute("DELETE FROM validacion WHERE enfermedad=? AND fecha_corte=?", (enf, fc))
        con.executemany("INSERT INTO validacion VALUES (?,?,?,?,?)", res)
        ok = all(x[3] == "OK" for x in res)
        con.execute("UPDATE corte SET validado=? WHERE enfermedad=? AND fecha_corte=?", (int(ok), enf, fc))
    for x in res:
        (log.info if x[3] == "OK" else log.error)("Validación %s %-28s %s %s", enf, x[2], x[3], x[4])
    return ok, pd.DataFrame(res, columns=["enfermedad", "fecha_corte", "prueba", "resultado", "detalle"])


def registrar_revision(enf, fc, revisor):
    """La persona responsable firma la revisión antes de difundir el reporte."""
    with conectar() as con:
        con.execute("UPDATE corte SET revisado_por=? WHERE enfermedad=? AND fecha_corte=?",
                    (f"{revisor} ({dt.datetime.now():%Y-%m-%d %H:%M})", enf, fc))
    log.info("Revisión humana registrada: %s %s por %s", enf, fc, revisor)


# =============================================================================
# 5. Cruce con una fuente publicada independiente: PDF semanal de la sala situacional
# =============================================================================
ESQUEMA_CRUCE = """
CREATE TABLE IF NOT EXISTS cruce_externo (
    enfermedad TEXT, fecha_corte TEXT, fuente TEXT, semana INT, publicado INT, base_datos INT,
    diferencia_pct REAL, resultado TEXT, detalle TEXT);
"""


def _descargar_pdf(url, destino):
    """Descarga lenta con reanudación (el servidor del CDC corta conexiones)."""
    import requests
    for _ in range(6):
        pos = destino.stat().st_size if destino.exists() else 0
        h = {"Range": f"bytes={pos}-"} if pos else {}
        with requests.get(url, headers=h, stream=True, timeout=900, allow_redirects=False) as r:
            if r.status_code in (301, 302):
                return None                        # el CDC redirige si el PDF aún no existe
            if r.status_code == 416:
                return destino
            r.raise_for_status()
            total = int(r.headers.get("Content-Range", "/0").split("/")[-1] or 0) or int(r.headers.get("Content-Length", 0)) + pos
            with open(destino, "ab" if pos and r.status_code == 206 else "wb") as f:
                for b in r.iter_content(1 << 16):
                    f.write(b)
        if destino.stat().st_size >= total:
            return destino
    raise IOError(f"Descarga incompleta: {url}")


def cruzar_pdf(enf, fc, tolerancia=(-2.0, 25.0)):
    """Compara el acumulado publicado en el PDF semanal (SE N) con el acumulado SE 1..N de la BD.

    Esperado: BD >= PDF (la BD es posterior y suma notificaciones tardías) y no mucho mayor.
    Resultado 'REVISAR' no detiene el proceso: lo decide una persona.
    """
    from pypdf import PdfReader
    anio = int(fc[:4])
    with conectar() as con:
        con.executescript(ESQUEMA_CRUCE)
        m = pd.read_sql("SELECT semana, SUM(casos) c FROM depto_semanal WHERE enfermedad=? AND fecha_corte=? "
                        "GROUP BY semana ORDER BY semana", con, params=(enf, fc))
    ult = int(m.semana.max())
    carpeta = C.DIR_RAW / "pdf_semanal"
    carpeta.mkdir(parents=True, exist_ok=True)
    fila = None
    for se in range(ult, ult - 5, -1):                     # el PDF más reciente ya publicado
        url = C.URL_SALA_PDF.format(anio=anio, se=se, evento=enf)
        pdf = _descargar_pdf(url, carpeta / f"{enf}_{anio}_SE{se:02d}.pdf")
        if pdf is None:
            continue
        texto = " ".join(re.sub(r"\s+", " ", p.extract_text() or "") for p in PdfReader(pdf).pages[:12])
        x = re.search(r"Hasta la SE ?(\d+)\D{0,15}?\d{4},? se han notificado (\d+) casos", texto)
        if not x:
            fila = (enf, fc, url, se, None, None, None, "NO DISPONIBLE", "no se encontró la frase del acumulado")
            break
        se_pdf, publicado = int(x.group(1)), int(x.group(2))
        bd = int(m[m.semana <= se_pdf].c.sum())
        dif = round((bd - publicado) / publicado * 100, 1)
        res = "OK" if tolerancia[0] <= dif <= tolerancia[1] else "REVISAR"
        fila = (enf, fc, url, se_pdf, publicado, bd, dif, res,
                f"PDF SE{se_pdf}: {publicado} | BD (SE1-{se_pdf}, corte {fc}): {bd} | sha256 {sha256(pdf)[:12]}")
        break
    if fila is None:
        fila = (enf, fc, C.URL_SALA_PDF, None, None, None, None, "NO DISPONIBLE", "no hay PDF publicado de las últimas 5 SE")
    with conectar() as con:
        con.executescript(ESQUEMA_CRUCE)
        con.execute("DELETE FROM cruce_externo WHERE enfermedad=? AND fecha_corte=?", (enf, fc))
        con.execute("INSERT INTO cruce_externo VALUES (?,?,?,?,?,?,?,?,?)", fila)
    (log.info if fila[7] == "OK" else log.warning)("Cruce PDF %s: %s %s", enf, fila[7], fila[8])
    return fila


# =============================================================================
# 6. Persistencia ligera para ejecuciones en la nube (sin estado entre ejecuciones)
# =============================================================================
def exportar_estado(ruta):
    """JSON pequeño con el último corte por enfermedad (para comparar la próxima semana)."""
    with conectar() as con:
        out = {}
        for enf in C.ENFERMEDADES:
            fc = pd.read_sql("SELECT MAX(fecha_corte) f FROM corte WHERE enfermedad=?", con, params=(enf,)).f.iloc[0]
            if fc:
                r = pd.read_sql("SELECT * FROM depto_resumen WHERE enfermedad=? AND fecha_corte=?", con, params=(enf, fc))
                r = r.drop(columns=["enfermedad", "fecha_corte"])
                # Repositorio público: sin celdas de 1-9 unidades (se guardan como vacías)
                for c in ["confirmados", "probables", "casos", "hospitalizados", "fall_investigacion",
                          "fall_confirmados", "fallecidos"]:
                    r[c] = r[c].astype("float").where(~r[c].between(1, C.UMBRAL_CELDA - 1))
                # Evitar reconstruir celdas suprimidas: solo se guarda lo necesario para el próximo corte
                r = r[["departamento", "casos", "fallecidos", "poblacion"]]
                r = r.astype(object).where(r.notna(), None)
                out[enf] = {"fecha_corte": fc, "depto_resumen": r.to_dict("records")}
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return ruta


def importar_estado(ruta):
    """Carga el corte anterior desde el JSON (solo si no existe ya en la BD)."""
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    with conectar() as con:
        for enf, d in datos.items():
            fc = d["fecha_corte"]
            if con.execute("SELECT 1 FROM corte WHERE enfermedad=? AND fecha_corte=?", (enf, fc)).fetchone():
                continue
            df = pd.DataFrame(d["depto_resumen"])
            df.insert(0, "fecha_corte", fc)
            df.insert(0, "enfermedad", enf)
            df.to_sql("depto_resumen", con, if_exists="append", index=False)
            con.execute("INSERT INTO corte (enfermedad, fecha_corte, fuente, validado, revisado_por) VALUES (?,?,?,?,?)",
                        (enf, fc, "estado_previo.json", 1, "importado"))
    log.info("Estado previo importado: %s", {k: v["fecha_corte"] for k, v in datos.items()})
