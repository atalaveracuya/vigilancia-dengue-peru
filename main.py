# -*- coding: utf-8 -*-
"""
Reporte semanal por departamento: dengue y leptospirosis (CDC-MINSA).

En Spyder: ejecute celda por celda con Ctrl+Enter (cada '# %%' es una celda).
Automático (Programador de tareas de Windows):  python main.py --auto
"""
# %% 0. Configuración
import sys

import pandas as pd

import config as C
import reporte
import vigilancia as V

V.configurar_log()
resultados = {}
print("Base de datos:", C.DB_PATH)

# %% 0b. Cargar el último corte de la semana anterior, si existe
if C.ESTADO_PREVIO.exists():
    V.importar_estado(C.ESTADO_PREVIO)

# %% 1-5. Descargar, extraer, cargar, validar y reportar cada enfermedad
for enf in C.ENFERMEDADES:
    carpeta = V.descargar(enf)               # 1. copia original (Excel + manifiesto con hashes)
    D = V.extraer(carpeta)                   # 2. tablas normalizadas
    fc = V.cargar_bd(D)                      # 3. SQLite, idempotente
    ok, val = V.validar(enf, fc)             # 4. controles automáticos
    try:                                     # 4b. cruce con el PDF semanal publicado
        cruce = V.cruzar_pdf(enf, fc)
    except Exception as e:                   # un fallo del cruce no debe impedir el reporte
        V.log.exception("Cruce con PDF no ejecutado")
        cruce = (enf, fc, None, None, None, None, None, "NO DISPONIBLE", f"error: {e}")
    salida, dep = reporte.generar(enf, fc)   # 5. HTML + CSV publicable
    resultados[enf] = {"fecha_corte": fc, "validado": ok, "cruce": cruce[7], "reporte": salida, "dep": dep, "validacion": val}
    print(f"{enf}: corte {fc} | validación {'OK' if ok else 'FALLA'} | cruce PDF {cruce[7]} ({cruce[8]}) | {salida}")
V.exportar_estado(C.ESTADO_PREVIO)   # para la próxima ejecución (con supresión <10)

# %% 6. Revisar en Spyder (Explorador de variables) antes de difundir
resultados["dengue"]["validacion"]
resultados["dengue"]["dep"][["departamento", "casos", "incidencia", "variacion_pct", "fallecidos", "letalidad"]].head(12)

# %% 7. (Manual) Firma de revisión humana y regeneración del reporte
# fc = resultados["dengue"]["fecha_corte"]
# V.registrar_revision("dengue", fc, "Nombre Apellido - cargo")
# reporte.generar("dengue", fc)

# %% 8. Consultas a la base histórica (ejemplo: evolución de Lambayeque entre cortes)
with V.conectar() as con:
    historico = pd.read_sql(
        "SELECT enfermedad, fecha_corte, casos, incidencia, fallecidos FROM depto_resumen "
        "WHERE departamento='LAMBAYEQUE' ORDER BY enfermedad, fecha_corte", con)
historico

# %% Modo automático: código de salida 2 si alguna validación falla
if __name__ == "__main__" and "--auto" in sys.argv:
    sys.exit(0 if all(r["validado"] for r in resultados.values()) else 2)
