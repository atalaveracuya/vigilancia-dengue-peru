# -*- coding: utf-8 -*-
"""
Reporte semanal por departamento: curva nacional, mapas, alertas y tablas.
Todo sale de la base SQLite: el reporte se puede regenerar para cualquier corte.
"""
import base64
import io
import logging

import geopandas as gpd
import matplotlib
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

import config as C  # noqa: E402
from vigilancia import conectar, norm_dep, suprimir  # noqa: E402

log = logging.getLogger("vigilancia")
MILES = FuncFormatter(lambda v, _: f"{int(v):,}".replace(",", " "))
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


def _png(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
    plt.close(fig)
    return base64.b64encode(buf.getvalue()).decode()


def _limpio(ax):
    for k in ("top", "right"):
        ax.spines[k].set_visible(False)


def fig_nacional(nac, enf):
    fig, ax = plt.subplots(figsize=(11, 4.3))
    anio = int(nac.anio.max())
    for y, c in ((anio - 3, "#1f3a93"), (anio - 2, "#3fa7d6"), (anio - 1, "#555")):
        s = nac[nac.anio == y].groupby("semana").casos.sum()
        if len(s):
            ax.plot(s.index, s.values, lw=1.8, color=c, label=str(y))
    conf = nac[(nac.anio == anio) & (nac.tipo == "confirmado")].set_index("semana").casos
    prob = nac[(nac.anio == anio) & (nac.tipo == "probable")].set_index("semana").casos.reindex(conf.index, fill_value=0)
    ax.bar(conf.index, conf.values, color="#d1495b", label=f"{anio} confirmados")
    ax.bar(prob.index, prob.values, bottom=conf.values, color="#f2a7a7", label=f"{anio} probables")
    ult = int(conf[conf > 0].index.max())
    ax.axvspan(ult - C.SEMANAS_INCOMPLETAS + .5, ult + .5, color="grey", alpha=.15)
    ax.yaxis.set_major_formatter(MILES); ax.grid(axis="y", alpha=.3); _limpio(ax)
    ax.set_xlim(.5, 53.5); ax.set_xlabel("Semana epidemiológica"); ax.set_ylabel("Casos")
    ax.set_title(f"{enf.capitalize()}: casos por semana, Perú (gris: semanas incompletas)", loc="left")
    ax.legend(frameon=False, fontsize=8, ncol=5)
    return _png(fig)


def _asegurar_geojson():
    if not C.GEOJSON.exists():
        import requests
        C.GEOJSON.parent.mkdir(parents=True, exist_ok=True)
        r = requests.get(C.GEOJSON_URL, timeout=120)
        r.raise_for_status()
        C.GEOJSON.write_bytes(r.content)
        log.info("Límites departamentales descargados de %s", C.GEOJSON_URL)


def fig_mapas(dep):
    _asegurar_geojson()
    geo = gpd.read_file(C.GEOJSON)
    geo["departamento"] = geo.NOMBDEP.map(norm_dep)
    g = geo.merge(dep, on="departamento", how="left")
    sin = sorted(set(dep.departamento) - set(geo.departamento))
    if sin:
        log.warning("No están en el mapa: %s", sin)
    fig, axs = plt.subplots(1, 2, figsize=(12, 8))
    g["clase"] = pd.cut(g.incidencia.fillna(0), [0, 10, 100, 500, 1000, 1e9], right=False,
                        labels=["<10", "10-99", "100-499", "500-999", "≥1000"])
    g.plot(column="clase", cmap="Reds", categorical=True, legend=True, ax=axs[0], edgecolor="white", linewidth=.6,
           legend_kwds={"title": "Incidencia x 100 mil", "loc": "lower left", "fontsize": 8})
    axs[0].set_title("Incidencia acumulada", loc="left")
    g["tend"] = pd.cut(g.variacion_pct, [-1e9, -25, -5, 5, 25, 1e9],
                       labels=["Baja >25 %", "Baja 5-25 %", "Estable ±5 %", "Sube 5-25 %", "Sube >25 %"])
    g[g.tend.isna()].plot(ax=axs[1], color="#e6e6e6", edgecolor="white", linewidth=.6)
    if g.tend.notna().any():
        g[g.tend.notna()].plot(column="tend", cmap="RdYlGn_r", categorical=True, legend=True, ax=axs[1],
                               edgecolor="white", linewidth=.6,
                               legend_kwds={"title": "Variación de casos", "loc": "lower left", "fontsize": 8})
    axs[1].set_title("Tendencia reciente (gris: <10 casos en el periodo previo)", loc="left")
    for ax in axs:
        ax.set_axis_off()
        for _, r in g.iterrows():
            p = r.geometry.representative_point()
            ax.annotate(r.departamento.title()[:13], (p.x, p.y), fontsize=5.5, ha="center")
    return _png(fig)


def fig_departamentos(w, top):
    fig, axs = plt.subplots(2, 3, figsize=(12, 5.5), sharex=True)
    for ax, d in zip(axs.flat, top):
        s = w.loc[d] if d in w.index else pd.Series(dtype=float)
        ax.bar(s.index, s.values, color="#d1495b")
        if len(s):
            ax.axvspan(s.index.max() - C.SEMANAS_INCOMPLETAS + .5, s.index.max() + .5, color="grey", alpha=.15)
        ax.set_title(d.title(), fontsize=9, loc="left"); ax.yaxis.set_major_formatter(MILES)
        ax.tick_params(labelsize=7); _limpio(ax)
    fig.suptitle("Casos por semana en los 6 departamentos con mayor incidencia", x=.01, ha="left")
    fig.tight_layout()
    return _png(fig)


def generar(enf, fc):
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
            motivos.append(f"casos {r.variacion_pct:+.0f} % en SE {s0}-{s1}")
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
        "Incidencia x100 mil": dep.incidencia.map(lambda v: f"{v:,.1f}" if pd.notna(v) else "-"),
        f"Var. SE {s0}-{s1}": dep.variacion_pct.map(lambda v: f"{v:+.0f} %" if pd.notna(v) else "n.c."),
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
.alerta{{background:#fff4e5;padding:8px 12px;border-left:4px solid #e8a33d}}img{{max-width:100%}}</style></head><body>
<h1>{E} en el Perú – reporte semanal por departamento</h1>
<p class="nota">Corte de la fuente: <b>{fc}</b> · Fuente: CDC-MINSA, Sala situacional diaria ({meta.fuente}) ·
Procesado: {meta.procesado_en} · Script v{meta.version_script}<br>
{estado} · Revisión humana: <b><!--REVISION-->{revisado}<!--/REVISION--></b></p>
<div class="kpi"><b>{int(tot.casos):,}</b>casos</div>
<div class="kpi"><b>{int(tot.confirmados):,}</b>confirmados</div>
<div class="kpi"><b>{int(tot.probables):,}</b>probables</div>
<div class="kpi"><b>{nac_inc:,.1f}</b>incidencia x100 mil</div>
<div class="kpi"><b>{int(tot.fallecidos):,}</b>fallecidos ({int(tot.fall_investigacion)} en investigación)</div>
<h2>1. Curva nacional</h2><img src="data:image/png;base64,{fig_nacional(X['nac'], enf)}">
<h2>2. Mapas por departamento</h2><img src="data:image/png;base64,{fig_mapas(dep)}">
<h2>3. Alertas para revisión (reglas automáticas; no son conclusiones)</h2>
<div class="alerta">{'<br>'.join(alertas) or 'Sin alertas.'}</div>
<h2>4. Departamentos con mayor incidencia</h2>
<img src="data:image/png;base64,{fig_departamentos(w, dep.departamento.head(6).tolist())}">
<h2>5. Tabla por departamento</h2>{pub.to_html(index=False)}
<h2>6. Curso de vida y sexo (nacional)</h2>{cvs_pub.to_html(index=False, classes="izq")}
<h2>7. Control de calidad</h2>
<p><b>7.1 Consistencia interna</b> (las tablas del tablero cuadran entre sí)</p>{tabla_val}
<p><b>7.2 Cruce con fuente publicada independiente</b> (PDF semanal de la sala situacional del CDC).
Se espera que la base (corte diario, posterior) sea igual o algo mayor que el PDF, por notificación tardía:
"OK" si la diferencia está entre -2 % y +25 %.</p>{tabla_cruce}
<h2>Notas metodológicas y límites</h2><ul class="nota">
<li>Casos = confirmados + probables notificados. Las últimas {C.SEMANAS_INCOMPLETAS} SE están incompletas (notificación tardía) y no entran en la tendencia.</li>
<li>Tendencia: SE {s0}-{s1} frente a las {C.VENTANA} SE previas; "n.c." si hubo menos de {C.UMBRAL_CELDA} casos previos.</li>
<li>Lima = DIRIS Lima Centro, Este, Norte, Sur + Lima Región. Población deducida de casos/incidencia publicadas por el CDC.</li>
<li>Fallecidos incluye los que están en investigación. La letalidad solo se calcula con ≥{C.UMBRAL_CELDA} fallecidos.</li>
<li>Celdas con 1 a {C.UMBRAL_CELDA - 1} unidades se muestran como "&lt;{C.UMBRAL_CELDA}". No se publican datos por distrito.</li>
<li>Límites departamentales: GeoJSON público (juaneladio/peru-geojson), solo para visualización.</li>
<li>Elaborado con herramientas automatizadas e IA. No reemplaza el análisis del CDC; requiere revisión humana antes de difundirse.</li></ul>
</body></html>"""
    C.DIR_OUT.mkdir(parents=True, exist_ok=True)
    salida = C.DIR_OUT / f"reporte_{enf}_{fc}.html"
    salida.write_text(html, encoding="utf-8")
    pub.to_csv(C.DIR_OUT / f"tabla_departamentos_{enf}_{fc}.csv", index=False, encoding="utf-8-sig")
    log.info("Reporte: %s", salida)
    return salida, dep
