# -*- coding: utf-8 -*-
"""
Configuración del pipeline de vigilancia (dengue / leptospirosis) - CDC-MINSA.
Edite solo este archivo para cambiar rutas, fuentes o umbrales.
"""
import os
from pathlib import Path

VERSION = "1.3.0"

# --- Rutas (relativas a la carpeta del proyecto) ---
BASE = Path(__file__).resolve().parent
DIR_RAW = BASE / "data" / "raw"          # copias originales descargadas (no se modifican)
DIR_REF = BASE / "data" / "ref"          # insumos de referencia (límites departamentales)
DIR_OUT = BASE / "reportes"              # reportes semanales
DIR_LOG = BASE / "logs"
DB_PATH = BASE / "data" / "vigilancia.sqlite"
GEOJSON = DIR_REF / "peru_departamental.geojson"
GEOJSON_URL = "https://raw.githubusercontent.com/juaneladio/peru-geojson/master/peru_departamental_simple.geojson"
DIR_DOCS = BASE / "docs"                  # sitio público (GitHub Pages)
ESTADO_PREVIO = BASE / "estado" / "estado_previo.json"

# --- Fuente pública oficial: Sala situacional diaria del CDC (app Shiny) ---
URL_SALA_DIARIA = "https://app7.dge.gob.pe/maps2/shiny_sala_diaria_web/?enf={enf}"
# PDF semanal de la sala situacional: fuente publicada independiente para el cruce
URL_SALA_PDF = "https://www.dge.gob.pe/portal/docs/vigilancia/sala/{anio}/SE{se:02d}/{evento}.pdf"
ENFERMEDADES = ["dengue", "leptospirosis"]
# Pestaña del tablero -> id del botón "Descargar Excel" -> nombre del archivo guardado
DESCARGAS = {
    "Edad y sexo": ("tab-dl_tbl_edad_sexo", "curso_vida_sexo.xlsx"),
    "Indicadores": ("tab-dl_tbl_dep", "departamentos.xlsx"),
    "Matrices semanales": ("tab-dl_casos_sem", "matriz_casos_semana.xlsx"),
}

# --- Navegador (Playwright). En su PC basta con: playwright install chromium ---
CHROMIUM_PATH = os.environ.get("CHROMIUM_PATH")   # opcional: ruta a un Chromium ya instalado
ESPERA_CARGA_S = 30     # el tablero tarda en calcular; aumente si su conexión es lenta
REINTENTOS = 3

# --- Reglas de publicación (Norma transversal, principio 6) ---
UMBRAL_CELDA = 10       # celdas con 1-9 unidades se muestran como "<10"

# --- Lima: la tabla de indicadores separa DIRIS y Lima Región; el mapa usa LIMA unificada ---
LIMA_PARTES = ["DIRIS LIMA CENTRO", "DIRIS LIMA ESTE", "DIRIS LIMA NORTE",
               "DIRIS LIMA SUR", "LIMA REGION"]

# --- Reporte ---
SEMANAS_INCOMPLETAS = 2   # últimas SE con notificación tardía: no entran en la tendencia
VENTANA = 3               # tendencia: últimas 3 SE completas vs las 3 previas
