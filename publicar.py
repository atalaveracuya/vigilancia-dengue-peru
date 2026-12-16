# -*- coding: utf-8 -*-
"""
Prepara el sitio público (docs/, GitHub Pages) a partir de la base de la última ejecución.

  python publicar.py                 -> copia reportes del último corte, actualiza datos públicos e índice
  python publicar.py --indice        -> solo regenera docs/index.html
  python publicar.py --aprobar USUARIO PR   -> marca como aprobados los reportes pendientes (lo usa el
                                              flujo que corre al fusionar el pull request)

Todo lo que entra en docs/ es público: solo agregados nacional/departamental, con celdas de 1-9
unidades suprimidas ("<10"). Nunca se publica el nivel distrital ni los archivos crudos.
"""
import datetime as dt
import html
import os
import re
import shutil
import sys

import pandas as pd

import config as C

DOCS = C.DIR_DOCS
REP = DOCS / "reportes"
DAT = DOCS / "datos"
MARCA = re.compile(r"<!--REVISION-->(.*?)<!--/REVISION-->", re.S)


def _sup(v):
    if v is None or pd.isna(v):
        return ""
    v = int(v)
    return f"<{C.UMBRAL_CELDA}" if 0 < v < C.UMBRAL_CELDA else str(v)


def _anexar(ruta, df, claves):
    """Agrega filas a un CSV histórico sin duplicar (reemplaza las de igual clave)."""
    if ruta.exists():
        viejo = pd.read_csv(ruta, dtype=str)
        df = df.astype(str)
        viejo = viejo.merge(df[claves].drop_duplicates(), on=claves, how="left", indicator=True)
        viejo = viejo[viejo._merge == "left_only"].drop(columns="_merge")
        df = pd.concat([viejo, df], ignore_index=True)
    df.sort_values(claves).to_csv(ruta, index=False, encoding="utf-8")


def publicar():
    import reporte                      # importación diferida: --aprobar solo necesita pandas
    import vigilancia as V
    REP.mkdir(parents=True, exist_ok=True)
    DAT.mkdir(parents=True, exist_ok=True)
    js = DOCS / "assets" / "plotly.min.js"
    if not js.exists():
        from plotly.offline import get_plotlyjs
        js.parent.mkdir(parents=True, exist_ok=True)
        js.write_text(get_plotlyjs(), encoding="utf-8")
    nuevos, resumen = [], []
    with V.conectar() as con:
        cortes = pd.read_sql("SELECT * FROM corte WHERE fuente LIKE 'http%' ORDER BY fecha_corte", con)
    for enf in C.ENFERMEDADES:
        c = cortes[cortes.enfermedad == enf]
        if c.empty:
            continue
        fc = c.fecha_corte.iloc[-1]
        destino = REP / fc
        if (destino / f"reporte_{enf}.html").exists():
            print(f"{enf}: el corte {fc} ya estaba publicado")
            continue
        destino.mkdir(parents=True, exist_ok=True)
        # El sitio comparte una sola copia de la librería de gráficos (docs/assets/plotly.min.js)
        salida, dep = reporte.generar(enf, fc, plotly_js="../../assets/plotly.min.js")
        shutil.copy(salida, destino / f"reporte_{enf}.html")
        shutil.copy(C.DIR_OUT / f"tabla_departamentos_{enf}_{fc}.csv", destino / f"tabla_departamentos_{enf}.csv")
        nuevos.append((enf, fc))

        # --- datos públicos (con supresión) ---
        chico = dep.casos.between(1, C.UMBRAL_CELDA - 1)
        cp = dep.confirmados.between(1, C.UMBRAL_CELDA - 1) | dep.probables.between(1, C.UMBRAL_CELDA - 1)
        h = pd.DataFrame({
            "enfermedad": enf, "fecha_corte": fc, "departamento": dep.departamento,
            "casos": dep.casos.map(_sup), "confirmados": dep.confirmados.map(_sup).where(~cp, f"<{C.UMBRAL_CELDA}*"),
            "probables": dep.probables.map(_sup).where(~cp, f"<{C.UMBRAL_CELDA}*"),
            "incidencia_100mil": dep.incidencia.round(1).where(~chico), "casos_3se_previas": dep.casos_previos.map(_sup), "casos_3se_recientes": dep.casos_recientes.map(_sup),
            "variacion_pct_3se": dep.variacion_pct,
            "fallecidos": dep.fallecidos.map(_sup), "letalidad_pct": dep.letalidad})
        _anexar(DAT / "historico_departamentos.csv", h, ["enfermedad", "fecha_corte", "departamento"])
        with V.conectar() as con:
            nac = pd.read_sql("SELECT anio, semana, tipo, casos FROM nacional_semanal WHERE enfermedad=? AND fecha_corte=?",
                              con, params=(enf, fc))
            val = pd.read_sql("SELECT enfermedad, fecha_corte, 'interna' AS tipo, prueba, resultado, detalle "
                              "FROM validacion WHERE enfermedad=? AND fecha_corte=?", con, params=(enf, fc))
            cr = pd.read_sql("SELECT enfermedad, fecha_corte, 'cruce_pdf' AS tipo, 'acumulado SE '||semana AS prueba, "
                             "resultado, detalle FROM cruce_externo WHERE enfermedad=? AND fecha_corte=?",
                             con, params=(enf, fc))
            tot = pd.read_sql("SELECT * FROM depto_resumen WHERE enfermedad=? AND fecha_corte=? AND departamento='TOTAL'",
                              con, params=(enf, fc)).iloc[0]
        nac["casos"] = nac.casos.map(_sup)
        nac.insert(0, "fecha_corte", fc)
        nac.to_csv(DAT / f"serie_nacional_{enf}.csv", index=False, encoding="utf-8")
        _anexar(DAT / "control_calidad.csv", pd.concat([val, cr]), ["enfermedad", "fecha_corte", "tipo", "prueba"])

        ok_val = (val.resultado == "OK").all()
        ok_cr = len(cr) and cr.resultado.iloc[0] == "OK"
        alertas = dep[(dep.incidencia >= 2 * tot.incidencia) | (dep.variacion_pct >= 25)].departamento.str.title().tolist()
        resumen.append(
            f"### {enf.capitalize()} – corte {fc}\n"
            f"- Casos: **{int(tot.casos):,}** ({int(tot.confirmados):,} confirmados, {int(tot.probables):,} probables) · "
            f"incidencia {tot.incidencia:,.1f} x100 mil · fallecidos {int(tot.fallecidos)} ({int(tot.fall_investigacion)} en investigación)\n"
            f"- Controles internos: {'✅ OK' if ok_val else '⚠️ FALLA'} · Cruce con PDF semanal: "
            f"{'✅ ' if ok_cr else '⚠️ '}{cr.resultado.iloc[0] if len(cr) else 'no ejecutado'}"
            f"{' (' + cr.detalle.iloc[0].split(' | sha256')[0] + ')' if len(cr) else ''}\n"
            f"- Departamentos con alerta (para revisar, no son conclusiones): {', '.join(alertas) or 'ninguno'}\n")
    indice()
    texto = ("## Reporte pendiente de revisión humana\n\n"
             "Generado automáticamente con datos públicos del CDC-MINSA y asistencia de IA. "
             "**Al fusionar este pull request el reporte se publica** en GitHub Pages y queda registrado "
             "quién lo aprobó. Si algo no cuadra, ciérrelo sin fusionar.\n\n"
             "Lista de revisión: (1) los totales coinciden con el tablero del CDC; (2) dos departamentos al azar "
             "coinciden; (3) las alertas tienen sentido epidemiológico; (4) el cruce con el PDF es razonable.\n\n"
             + "\n".join(resumen))
    (C.BASE / "resumen_pr.md").write_text(texto, encoding="utf-8")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"nuevo={'true' if nuevos else 'false'}\n")
            f.write(f"corte={max((fc for _, fc in nuevos), default='')}\n")
    print("Publicados:", nuevos or "nada nuevo")
    return nuevos


def aprobar(usuario, pr):
    sello = f"✅ Aprobado por @{usuario} el {dt.date.today():%d/%m/%Y} (pull request #{pr})"
    n = 0
    for f in REP.glob("*/reporte_*.html"):
        t = f.read_text(encoding="utf-8")
        m = MARCA.search(t)
        if m and "PENDIENTE" in m.group(1):
            f.write_text(MARCA.sub(f"<!--REVISION-->{sello}<!--/REVISION-->", t), encoding="utf-8")
            n += 1
    indice()
    print(f"Reportes aprobados: {n}")


def indice():
    filas = []
    for d in sorted(REP.glob("*"), reverse=True):
        celdas = []
        for enf in C.ENFERMEDADES:
            f = d / f"reporte_{enf}.html"
            if f.exists():
                m = MARCA.search(f.read_text(encoding="utf-8"))
                estado = "✅ aprobado" if m and "Aprobado" in m.group(1) else "⏳ pendiente"
                celdas.append(f'<a href="reportes/{d.name}/reporte_{enf}.html">{enf.capitalize()}</a> '
                              f'<small>({estado})</small>')
            else:
                celdas.append("—")
        filas.append(f"<tr><td>{d.name}</td><td>{'</td><td>'.join(celdas)}</td></tr>")
    tabla = "\n".join(filas) or '<tr><td colspan="3">Aún no hay reportes aprobados.</td></tr>'
    cab = "".join(f"<th>{e.capitalize()}</th>" for e in C.ENFERMEDADES)
    (DOCS / "index.html").write_text(f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vigilancia de dengue y leptospirosis en el Perú – reportes semanales</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;max-width:900px;margin:auto;padding:20px;color:#222;line-height:1.5}}
table{{border-collapse:collapse;width:100%}}th,td{{border-bottom:1px solid #ddd;padding:6px;text-align:left}}
th{{background:#f3f3f3}}.nota{{font-size:13px;color:#555}}</style></head><body>
<h1>Dengue y leptospirosis en el Perú: reportes semanales por departamento</h1>
<p>Reportes generados cada martes a partir de la <a href="https://app7.dge.gob.pe/maps2/shiny_sala_diaria_web/?enf=dengue">
Sala situacional diaria del CDC-MINSA</a>, validados automáticamente y cruzados con el PDF semanal publicado.
Cada reporte se publica solo después de la revisión de una persona.</p>
<table><tr><th>Corte</th>{cab}</tr>
{tabla}</table>
<h2>Datos abiertos (agregados, con supresión de celdas &lt;10)</h2>
<ul><li><a href="datos/historico_departamentos.csv">historico_departamentos.csv</a> – un registro por enfermedad, corte y departamento</li>
<li><a href="datos/serie_nacional_dengue.csv">serie_nacional_dengue.csv</a> · <a href="datos/serie_nacional_leptospirosis.csv">serie_nacional_leptospirosis.csv</a> – casos por semana, último corte</li>
<li><a href="datos/control_calidad.csv">control_calidad.csv</a> – resultado de cada control y del cruce con el PDF</li></ul>
<p class="nota">Fuente: Centro Nacional de Epidemiología, Prevención y Control de Enfermedades (CDC-MINSA). Las cifras de las
últimas semanas se revisan al alza por notificación tardía. Este sitio no es oficial ni reemplaza la información del CDC.
Elaborado con herramientas automatizadas y asistencia de IA; cada publicación fue revisada por una persona.
Código y metodología: <a href="https://github.com/atalaveracuya/vigilancia-dengue-peru">repositorio</a>.
Actualizado: {html.escape(dt.datetime.now().strftime('%d/%m/%Y %H:%M'))}.</p>
</body></html>""", encoding="utf-8")


if __name__ == "__main__":
    if "--aprobar" in sys.argv:
        i = sys.argv.index("--aprobar")
        aprobar(sys.argv[i + 1], sys.argv[i + 2])
    elif "--indice" in sys.argv:
        indice()
    else:
        import vigilancia as V
        V.configurar_log()
        publicar()
