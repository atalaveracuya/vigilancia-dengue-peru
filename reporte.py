# -*- coding: utf-8 -*-
"""
Reporte semanal por departamento: curva nacional, mapas, alertas y tablas.
Todo sale de la base SQLite: el reporte se puede regenerar para cualquier corte.
"""
import logging

import geopandas as gpd
import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio
from plotly.subplots import make_subplots

import config as C
from vigilancia import conectar, norm_dep, suprimir

log = logging.getLogger("vigilancia")
NUMS = ["confirmados", "probables", "casos", "hospitalizados", "fall_investigacion",
        "fall_confirmados", "fallecidos", "poblacion"]


def datos(enf, fc):
    with conectar() as con:
        q = lambda s, p=(enf, fc): pd.read_sql(s, con, params=p)  # noqa: E731
        out = {
            "res": q("SELECT * FROM depto_resumen WHERE enfermedad=? AND fecha_corte=?"),
            "nac": q("SELECT * FROM nacional_semanal WHERE enfermedad=? AND fecha_corte=?"),
            "dsem": q("SELECT * FROM depto_semanal WHERE enfermedad=? AND fecha_corte=?"),
            "cvs": q("SELECT * FROM curso_vida_sexo WHERE enfermedad=? AND fecha_corte=? ORDER BY rowid"),
            "val": q("SELECT * FROM validacion WHERE enfermedad=? AND fecha_corte=?"),
            "cruce": q("SELECT * FROM cruce_externo WHERE enfermedad=? AND fecha_corte=?"),
            "meta": q("SELECT * FROM corte WHERE enfermedad=? AND fecha_corte=?").iloc[0],
        }
        prev = q("SELECT MAX(fecha_corte) f FROM corte WHERE enfermedad=? AND fecha_corte<?").f.iloc[0]
        out["prev"] = prev
        out["res_prev"] = q("SELECT * FROM depto_resumen WHERE enfermedad=? AND fecha_corte=?", (enf, prev)) if prev else None
    return out


def unificar_lima(res):
    """Devuelve 25 departamentos como en el mapa: LIMA = DIRIS Lima + Lima Región."""
    r = res[res.departamento != "TOTAL"].copy()
    for c in NUMS:
        r[c] = pd.to_numeric(r[c], errors="coerce")
    partes = r.departamento.isin(C.LIMA_PARTES)
    lima = r[partes][NUMS].sum(min_count=1)
    lima["departamento"] = "LIMA"
    r = pd.concat([r[~partes], lima.to_frame().T], ignore_index=True)
    for c in NUMS:
        r[c] = pd.to_numeric(r[c], errors="coerce")
    r["incidencia"] = (r.casos / r.poblacion * 1e5).round(1)
    r["letalidad"] = (r.fallecidos / r.casos * 100).where(r.fallecidos >= C.UMBRAL_CELDA).round(2)
    r["pct_probables"] = (r.probables / r.casos * 100).round(1)
    return r


def tendencia(dsem):
    """Variación %: últimas VENTANA SE completas vs las VENTANA previas, por departamento."""
    w = dsem.pivot_table(index="departamento", columns="semana", values="casos", aggfunc="sum", fill_value=0)
    ult = int(w.columns.max()) - C.SEMANAS_INCOMPLETAS
    a = w[[s for s in w.columns if ult - C.VENTANA < s <= ult]].sum(axis=1)
    b = w[[s for s in w.columns if ult - 2 * C.VENTANA < s <= ult - C.VENTANA]].sum(axis=1)
    t = pd.DataFrame({"casos_recientes": a, "casos_previos": b})
    t["variacion_pct"] = ((a - b) / b * 100).where(b >= C.UMBRAL_CELDA).round(0)
    return t.reset_index(), (ult - C.VENTANA + 1, ult), w


# -----------------------------------------------------------------------------
# Gráficos interactivos (Plotly): al pasar el cursor se ven los datos.
# Los textos emergentes respetan la supresión: valores de 1 a 9 se muestran "<10".
# -----------------------------------------------------------------------------
CFG = {"displaylogo": False, "responsive": True,
       "modeBarButtonsToRemove": ["select2d", "lasso2d", "autoScale2d"]}
GRIS = "rgba(128,128,128,0.15)"


def _n(v):
    """Número para texto emergente, con supresión de celdas pequeñas."""
    if v is None or pd.isna(v):
        return "-"
    v = int(v)
    return f"<{C.UMBRAL_CELDA}" if 0 < v < C.UMBRAL_CELDA else f"{v:,}"


def _div(fig, plotly_js):
    return pio.to_html(fig, full_html=False, include_plotlyjs=plotly_js, config=CFG)


def _base(fig, titulo, alto):
    fig.update_layout(title=dict(text=titulo, x=0, font=dict(size=15)), height=alto, template="plotly_white",
                      margin=dict(l=50, r=20, t=60, b=40), font=dict(family="Segoe UI, Arial, sans-serif"),
                      hoverlabel=dict(bgcolor="white", font_size=12), legend=dict(orientation="h", y=1.08, x=1, xanchor="right"))
    return fig


def fig_nacional(nac, enf, plotly_js=True):
    anio = int(nac.anio.max())
    fig = go.Figure()
    conf = nac[(nac.anio == anio) & (nac.tipo == "confirmado")].groupby("semana").casos.sum()
    prob = nac[(nac.anio == anio) & (nac.tipo == "probable")].groupby("semana").casos.sum().reindex(conf.index, fill_value=0)
    tot = conf + prob
    for nombre, serie, color in ((f"{anio} confirmados", conf, "#d1495b"), (f"{anio} probables", prob, "#f2a7a7")):
        fig.add_bar(x=serie.index, y=serie.values, name=nombre, marker_color=color,
                    customdata=[[_n(v), _n(t)] for v, t in zip(serie.values, tot.values)],
                    hovertemplate="%{customdata[0]}<extra>" + nombre + "</extra>")
    for y, c in ((anio - 3, "#1f3a93"), (anio - 2, "#3fa7d6"), (anio - 1, "#555")):
        s = nac[nac.anio == y].groupby("semana").casos.sum()
        if len(s):
            fig.add_scatter(x=s.index, y=s.values, name=str(y), mode="lines", line=dict(color=c, width=2),
                            customdata=[_n(v) for v in s.values], hovertemplate="%{customdata}<extra>" + str(y) + "</extra>")
    fig.add_scatter(x=tot.index, y=tot.values, name=f"{anio} total", mode="markers", marker=dict(size=1, opacity=0),
                    showlegend=False, customdata=[_n(v) for v in tot.values],
                    hovertemplate="<b>%{customdata}</b><extra>" + f"{anio} total</extra>")
    ult = int(conf[conf > 0].index.max()) if (conf > 0).any() else 52
    fig.add_vrect(x0=ult - C.SEMANAS_INCOMPLETAS + .5, x1=ult + .5, fillcolor=GRIS, line_width=0,
                  annotation_text="incompletas", annotation_position="top left", annotation_font_size=10)
    fig.update_layout(barmode="stack", hovermode="x unified")
    fig.update_xaxes(title="Semana epidemiológica", range=[.5, 53.5], dtick=4)
    fig.update_yaxes(title="Casos", tickformat=",")
    _base(fig, f"{enf.capitalize()}: casos por semana, Perú", 430)
    fig.update_xaxes(hoverformat="d", unifiedhovertitle=dict(text="SE %{x}"))
    return _div(fig, plotly_js)


def _asegurar_geojson():
    if not C.GEOJSON.exists():
        import requests
        C.GEOJSON.parent.mkdir(parents=True, exist_ok=True)
        r = requests.get(C.GEOJSON_URL, timeout=120)
        r.raise_for_status()
        C.GEOJSON.write_bytes(r.content)
        log.info("Límites departamentales descargados de %s", C.GEOJSON_URL)


def _anillos(geom):
    """Coordenadas x, y de los anillos exteriores de un (multi)polígono, separados por None."""
    xs, ys = [], []
    for poli in getattr(geom, "geoms", [geom]):
        x, y = poli.exterior.coords.xy
        xs += list(x) + [None]
        ys += list(y) + [None]
    return xs, ys


def _mapa(g, columna, colores, titulo, sin_dato, etiqueta_var="Variación reciente"):
    """Mapa dibujado como polígonos propios (sin mapa base ni servicios externos)."""
    fig = go.Figure()
    for clase, color in list(colores.items()) + [(None, "#e6e6e6")]:
        nombre = sin_dato if clase is None else clase
        fig.add_scatter(x=[None], y=[None], mode="markers", marker=dict(size=12, color=color, symbol="square"),
                        name=nombre, legendgroup=nombre, hoverinfo="skip")
    for _, r in g.iterrows():
        clase = r[columna] if pd.notna(r[columna]) and r[columna] in colores else None
        color = colores.get(clase, "#e6e6e6")
        nombre = sin_dato if clase is None else clase
        xs, ys = _anillos(r.geometry)
        texto = (f"<b>{r.nombre}</b><br>Casos: {r.t_casos}<br>Incidencia: {r.t_inc} x100 mil"
                 f"<br>{etiqueta_var}: {r.t_var}<br>Fallecidos: {r.t_fall}<br>Letalidad: {r.t_let}")
        fig.add_scatter(x=xs, y=ys, fill="toself", fillcolor=color, mode="lines", line=dict(color="white", width=.8),
                        hoveron="fills", text=texto, hoverinfo="text", name=r.nombre, legendgroup=nombre,
                        showlegend=False)
        p = r.geometry.representative_point()
        fig.add_annotation(x=p.x, y=p.y, text=r.nombre[:13], showarrow=False, font=dict(size=8, color="#333"))
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False, scaleanchor="x", scaleratio=1)
    _base(fig, titulo, 620)
    fig.update_layout(margin=dict(l=0, r=0, t=70, b=0), hovermode="closest",
                      legend=dict(orientation="v", x=0, y=0, xanchor="left", yanchor="bottom",
                                  bgcolor="rgba(255,255,255,.85)", itemclick=False, itemdoubleclick=False))
    return fig


def fig_mapas(dep, periodo, plotly_js=False):
    """periodo = (s0, s1): SE recientes completas; se comparan con las VENTANA SE previas."""
    s0, s1 = periodo
    p0, p1 = s0 - C.VENTANA, s0 - 1
    _asegurar_geojson()
    geo = gpd.read_file(C.GEOJSON)
    geo["departamento"] = geo.NOMBDEP.map(norm_dep)
    sin = sorted(set(dep.departamento) - set(geo.departamento))
    if sin:
        log.warning("No están en el mapa: %s", sin)
    geo["geometry"] = geo.geometry.simplify(0.01, preserve_topology=True)
    g = geo[["departamento", "geometry"]].merge(dep, on="departamento", how="left")
    g["nombre"] = g.departamento.str.title()
    g["t_casos"] = g.casos.map(_n)
    g["t_inc"] = g.incidencia.where(g.casos >= C.UMBRAL_CELDA).map(lambda v: f"{v:,.1f}" if pd.notna(v) else "-")
    g["t_var"] = g.variacion_pct.map(lambda v: f"{v:+.0f} %" if pd.notna(v) else "n.c.")
    g["t_fall"] = g.fallecidos.map(_n)
    g["t_let"] = g.letalidad.map(lambda v: f"{v:.2f} %" if pd.notna(v) else "n.c.")
    g["clase"] = pd.cut(g.incidencia.fillna(0), [0, 10, 100, 500, 1000, 1e9], right=False,
                        labels=["<10", "10-99", "100-499", "500-999", "≥1000"]).astype(str)
    g["tend"] = pd.cut(g.variacion_pct, [-1e9, -25, -5, 5, 25, 1e9],
                       labels=["Baja >25 %", "Baja 5-25 %", "Estable ±5 %", "Sube 5-25 %", "Sube >25 %"]).astype(object)
    inc = {"<10": "#fee5d9", "10-99": "#fcae91", "100-499": "#fb6a4a", "500-999": "#de2d26", "≥1000": "#a50f15"}
    ten = {"Baja >25 %": "#1a9850", "Baja 5-25 %": "#91cf60", "Estable ±5 %": "#ffffbf",
           "Sube 5-25 %": "#fc8d59", "Sube >25 %": "#d73027"}
    f1 = _mapa(g, "clase", inc, "Incidencia acumulada (x100 mil)", "sin dato", f"Variación SE {s0}-{s1}")
    f2 = _mapa(g, "tend", ten, f"Tendencia reciente de casos<br><span style='font-size:12px;color:#555'>SE {s0}-{s1} frente a SE {p0}-{p1}</span>",
               "<10 casos previos (n.c.)", f"Variación SE {s0}-{s1} vs. {p0}-{p1}")
    nota = (f'<p class="nota"><b>Periodo de referencia de la tendencia:</b> casos de las SE {s0}-{s1} (últimas '
            f'{C.VENTANA} semanas completas) frente a las SE {p0}-{p1} (las {C.VENTANA} semanas anteriores). '
            f'Se excluyen las {C.SEMANAS_INCOMPLETAS} semanas más recientes por notificación tardía. "n.c." (gris): '
            f'menos de {C.UMBRAL_CELDA} casos en el periodo anterior, no se calcula.</p>')
    return (f'<div class="mapas"><div>{_div(f1, plotly_js)}</div><div>{_div(f2, False)}</div></div>{nota}')


def fig_departamentos(w, top, plotly_js=False):
    fig = make_subplots(rows=2, cols=3, subplot_titles=[d.title() for d in top], horizontal_spacing=.06,
                        vertical_spacing=.14)
    for k, d in enumerate(top):
        r, c = divmod(k, 3)
        s = w.loc[d] if d in w.index else pd.Series(dtype=float)
        fig.add_bar(x=s.index, y=s.values, marker_color="#d1495b", showlegend=False, row=r + 1, col=c + 1,
                    customdata=[_n(v) for v in s.values], name=d.title(),
                    hovertemplate="<b>" + d.title() + "</b><br>SE %{x}: %{customdata} casos<extra></extra>")
        if len(s):
            fig.add_vrect(x0=s.index.max() - C.SEMANAS_INCOMPLETAS + .5, x1=s.index.max() + .5,
                          fillcolor=GRIS, line_width=0, row=r + 1, col=c + 1)
    fig.update_yaxes(tickformat=",")
    _base(fig, "Casos por semana en los 6 departamentos con mayor incidencia (gris: semanas incompletas)", 560)
    return _div(fig, plotly_js)


def generar(enf, fc, plotly_js=True):
    """plotly_js=True incrusta la librería (archivo autónomo, ~4.6 MB); una ruta .js la enlaza (sitio web)."""
    X = datos(enf, fc)
    res, meta = X["res"], X["meta"]
    tot = res[res.departamento == "TOTAL"].iloc[0]
    dep = unificar_lima(res)
    tend, (s0, s1), w = tendencia(X["dsem"])
    dep = dep.merge(tend, on="departamento", how="left").sort_values("incidencia", ascending=False)
    if X["res_prev"] is not None and len(X["res_prev"]):
        p = unificar_lima(X["res_prev"])[["departamento", "casos"]].rename(columns={"casos": "casos_prev"})
        dep = dep.merge(p, on="departamento", how="left")
        dep["nuevos_desde_corte_previo"] = dep.casos - dep.casos_prev
    nac_inc = float(tot.incidencia)

    alertas = []
    for _, r in dep.iterrows():
        motivos = []
        if r.casos >= C.UMBRAL_CELDA and r.incidencia >= 2 * nac_inc:
            motivos.append(f"incidencia {r.incidencia:,.0f} (≥2× nacional)")
        if pd.notna(r.variacion_pct) and r.variacion_pct >= 25:
            motivos.append(f"casos {r.variacion_pct:+.0f} % (SE {s0}-{s1} vs. {s0 - C.VENTANA}-{s0 - 1})")
        if r.casos >= 100 and r.pct_probables >= 60:
            motivos.append(f"{r.pct_probables:.0f} % aún probables")
        if pd.notna(r.letalidad) and r.letalidad >= 2 * float(tot.letalidad or 0) > 0:
            motivos.append(f"letalidad {r.letalidad:.2f} % (≥2× nacional)")
        if motivos:
            alertas.append(f"<b>{r.departamento.title()}</b>: " + " · ".join(motivos))

    pub = pd.DataFrame({
        "Departamento": dep.departamento.str.title(),
        "Casos": dep.casos.map(suprimir),
        "% probables": dep.pct_probables.where(dep.casos >= C.UMBRAL_CELDA).map(lambda v: f"{v:.0f} %" if pd.notna(v) else "-"),
        # con <10 casos la incidencia permitiría recalcular la cifra suprimida
        "Incidencia x100 mil": dep.incidencia.where(dep.casos >= C.UMBRAL_CELDA).map(lambda v: f"{v:,.1f}" if pd.notna(v) else "-"),
        f"Casos SE {s0 - C.VENTANA}-{s0 - 1}": dep.casos_previos.map(suprimir),
        f"Casos SE {s0}-{s1}": dep.casos_recientes.map(suprimir),
        "Var. %": dep.variacion_pct.map(lambda v: f"{v:+.0f} %" if pd.notna(v) else "n.c."),
        "Fallecidos (incl. en inv.)": dep.fallecidos.map(suprimir),
        "Letalidad %": dep.letalidad.map(lambda v: f"{v:.2f}" if pd.notna(v) else "n.c."),
    })
    if dep.hospitalizados.notna().any():
        pub.insert(5, "Hospitalizados", dep.hospitalizados.map(suprimir))
    cvs = X["cvs"].copy()
    cvs["%"] = (cvs.casos / cvs.groupby("dimension").casos.transform("sum") * 100).round(1)
    cvs_pub = pd.DataFrame({"Dimensión": cvs.dimension, "Categoría": cvs.categoria,
                            "Casos": cvs.casos.map(suprimir), "%": cvs["%"]})

    ok = (X["val"].resultado == "OK").all() and len(X["val"])
    estado = "✅ validaciones automáticas OK" if ok else "⚠️ HAY VALIDACIONES FALLIDAS: NO DIFUNDIR"
    if len(X["cruce"]) and X["cruce"].resultado.iloc[0] != "OK":
        estado += f" · ⚠️ cruce con PDF: {X['cruce'].resultado.iloc[0]}"
    revisado = meta.revisado_por or "PENDIENTE – no difundir hasta la revisión humana"
    tabla_val = X["val"][["prueba", "resultado", "detalle"]].to_html(index=False, classes="izq")
    cr = X["cruce"]
    tabla_cruce = (cr.rename(columns={"semana": "SE", "publicado": "PDF publicado", "base_datos": "Base de datos",
                                      "diferencia_pct": "Dif. %", "resultado": "Resultado", "detalle": "Detalle"})
                   [["SE", "PDF publicado", "Base de datos", "Dif. %", "Resultado", "Detalle"]].to_html(index=False, classes="izq")
                   if len(cr) else "<p>No ejecutado.</p>")
    E = enf.capitalize()
    html = f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<title>{E} – reporte semanal {fc}</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;max-width:1100px;margin:auto;padding:20px;color:#222}}
table{{border-collapse:collapse;font-size:12px;width:100%;margin-bottom:10px}}th,td{{border-bottom:1px solid #ddd;padding:4px 6px;text-align:right}}
th:first-child,td:first-child,.izq td:nth-child(2),.izq th:nth-child(2){{text-align:left}}th{{background:#f3f3f3}}.kpi{{display:inline-block;margin:6px 22px 6px 0}}
.kpi b{{font-size:22px;display:block}}.nota{{font-size:11px;color:#666}}
.alerta{{background:#fff4e5;padding:8px 12px;border-left:4px solid #e8a33d}}img{{max-width:100%}}
.mapas{{display:grid;grid-template-columns:1fr 1fr;gap:10px}}@media(max-width:800px){{.mapas{{grid-template-columns:1fr}}}}.mapas>div{{min-width:0;overflow:hidden}}</style></head><body>
<h1>{E} en el Perú – reporte semanal por departamento</h1>
<p class="nota">Corte de la fuente: <b>{fc}</b> · Fuente: CDC-MINSA, Sala situacional diaria ({meta.fuente}) ·
Procesado: {meta.procesado_en} · Script v{meta.version_script}<br>
{estado} · Revisión humana: <b><!--REVISION-->{revisado}<!--/REVISION--></b></p>
<div class="kpi"><b>{int(tot.casos):,}</b>casos</div>
<div class="kpi"><b>{int(tot.confirmados):,}</b>confirmados</div>
<div class="kpi"><b>{int(tot.probables):,}</b>probables</div>
<div class="kpi"><b>{nac_inc:,.1f}</b>incidencia x100 mil</div>
<div class="kpi"><b>{int(tot.fallecidos):,}</b>fallecidos ({int(tot.fall_investigacion)} en investigación)</div>
<p class="nota">💡 Pase el cursor sobre los gráficos y mapas para ver los datos. Puede acercar (arrastrar), y doble clic para volver.</p>
<h2>1. Curva nacional</h2>{fig_nacional(X['nac'], enf, plotly_js)}
<h2>2. Mapas por departamento</h2>{fig_mapas(dep, (s0, s1))}
<h2>3. Alertas para revisión (reglas automáticas; no son conclusiones)</h2>
<div class="alerta">{'<br>'.join(alertas) or 'Sin alertas.'}</div>
<h2>4. Departamentos con mayor incidencia</h2>
{fig_departamentos(w, dep.departamento.head(6).tolist())}
<h2>5. Tabla por departamento</h2>
<p class="nota">Var. % = (casos SE {s0}-{s1} − casos SE {s0 - C.VENTANA}-{s0 - 1}) ÷ casos SE {s0 - C.VENTANA}-{s0 - 1} × 100.
Se usan las últimas {C.VENTANA} semanas completas; "n.c." si el periodo anterior tuvo menos de {C.UMBRAL_CELDA} casos.</p>
{pub.to_html(index=False)}
<h2>6. Curso de vida y sexo (nacional)</h2>{cvs_pub.to_html(index=False, classes="izq")}
<h2>7. Control de calidad</h2>
<p><b>7.1 Consistencia interna</b> (las tablas del tablero cuadran entre sí)</p>{tabla_val}
<p><b>7.2 Cruce con fuente publicada independiente</b> (PDF semanal de la sala situacional del CDC).
Se espera que la base (corte diario, posterior) sea igual o algo mayor que el PDF, por notificación tardía:
"OK" si la diferencia está entre -2 % y +25 %.</p>{tabla_cruce}
<h2>Notas metodológicas y límites</h2><ul class="nota">
<li>Casos = confirmados + probables notificados. Las últimas {C.SEMANAS_INCOMPLETAS} SE están incompletas (notificación tardía) y no entran en la tendencia.</li>
<li>Tendencia: SE {s0}-{s1} frente a las SE {s0 - C.VENTANA}-{s0 - 1}; "n.c." si hubo menos de {C.UMBRAL_CELDA} casos previos.</li>
<li>Lima = DIRIS Lima Centro, Este, Norte, Sur + Lima Región. Población deducida de casos/incidencia publicadas por el CDC.</li>
<li>Fallecidos incluye los que están en investigación. La letalidad solo se calcula con ≥{C.UMBRAL_CELDA} fallecidos.</li>
<li>Celdas con 1 a {C.UMBRAL_CELDA - 1} unidades se muestran como "&lt;{C.UMBRAL_CELDA}". No se publican datos por distrito.</li>
<li>Límites departamentales: GeoJSON público (juaneladio/peru-geojson), solo para visualización.</li>
<li>Elaborado con herramientas automatizadas e IA. No reemplaza el análisis del CDC; requiere revisión humana antes de difundirse.</li></ul>
<script>window.addEventListener("load",function(){{document.querySelectorAll(".js-plotly-plot").forEach(function(d){{Plotly.Plots.resize(d);}});}});</script>
</body></html>"""
    C.DIR_OUT.mkdir(parents=True, exist_ok=True)
    salida = C.DIR_OUT / f"reporte_{enf}_{fc}.html"
    salida.write_text(html, encoding="utf-8")
    pub.to_csv(C.DIR_OUT / f"tabla_departamentos_{enf}_{fc}.csv", index=False, encoding="utf-8-sig")
    log.info("Reporte: %s", salida)
    return salida, dep
