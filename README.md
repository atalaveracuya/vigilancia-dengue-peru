# Vigilancia de dengue y leptospirosis en el Perú

Reportes semanales **por departamento**, con mapas, a partir de datos públicos del CDC-MINSA.
Se generan solos cada martes, pasan controles de calidad automáticos y **solo se publican después
de que una persona los revisa y aprueba**.

🌐 Sitio público: https://atalaveracuya.github.io/vigilancia-dengue-peru/

> Este sitio **no es oficial** ni reemplaza la información del CDC-MINSA. Se elabora con
> herramientas automatizadas y asistencia de IA; la responsabilidad de cada publicación es de quien la aprueba.

## Cómo funciona

```
martes 13:07 (Lima)                                    GitHub Actions
 ├─ 1. Descarga  Sala situacional diaria del CDC (Excel por departamento, semana, edad y sexo)
 ├─ 2. Base      SQLite con historial de cortes (solo en el ejecutor; no se sube completa)
 ├─ 3. Valida    7 controles internos (sumas, confirmados+probables, serie vs. total, no retrocede…)
 ├─ 4. Cruza     acumulado contra el PDF semanal publicado por el CDC (tolerancia −2 % a +25 %)
 ├─ 5. Reporte   HTML con curva nacional, mapas, alertas y tablas con celdas <10 suprimidas
 └─ 6. Pull request "pendiente de revisión"  ──►  una persona revisa  ──►  fusiona = aprueba
                                                                         └─ se sella "Aprobado por @usuario"
                                                                            y GitHub Pages lo publica
```

Si no lo apruebas, **cierra el pull request sin fusionar** y no se publica nada.

## Revisión humana (5-10 minutos)

1. Los 4 totales del reporte (casos, confirmados, probables, fallecidos) coinciden con el
   [tablero del CDC](https://app7.dge.gob.pe/maps2/shiny_sala_diaria_web/?enf=dengue).
2. Dos departamentos al azar y uno con alerta coinciden con la pestaña "Indicadores".
3. Las alertas tienen sentido epidemiológico (p. ej., traslados de casos graves a Lima).
4. El cruce con el PDF semanal está dentro de lo esperado.
5. Fusionar el pull request.

## Reglas de publicación

- Solo agregados nacionales y departamentales; nunca distritos, microdatos ni datos personales.
- Celdas de 1 a 9 se muestran como `<10`; si confirmados o probables es <10, se suprimen ambos (`<10*`)
  y la incidencia de departamentos con <10 casos queda vacía.
- La letalidad solo se calcula con 10 o más fallecidos.
- Las 2 últimas semanas epidemiológicas se excluyen de la tendencia (notificación tardía).
- Las alertas son reglas para revisar, no conclusiones.

## Datos abiertos (`docs/datos/`)

| Archivo | Contenido |
|---|---|
| `historico_departamentos.csv` | Un registro por enfermedad, corte y departamento |
| `serie_nacional_<enfermedad>.csv` | Casos por semana epidemiológica (último corte) |
| `control_calidad.csv` | Resultado de cada control y del cruce con el PDF |

## Uso local (Spyder)

```bash
conda env create -f environment.yml   # o: pip install -r requirements.txt
python -m playwright install chromium
```

Abre `main.py` en Spyder y ejecuta celda por celda (`Ctrl+Enter`), o todo con `python main.py`.
Para preparar el sitio: `python publicar.py`.

| Archivo | Qué hace |
|---|---|
| `config.py` | Rutas, URLs, enfermedades, umbrales |
| `vigilancia.py` | Descarga, base de datos, validación y cruce con el PDF |
| `reporte.py` | Gráficos, mapas y reporte HTML |
| `main.py` | Flujo completo |
| `publicar.py` | Sitio público, datos abiertos y sello de aprobación |
| `estado/estado_previo.json` | Totales por departamento del último corte (para comparar) |

## Fuentes

- CDC-MINSA, Sala situacional diaria y PDF semanal de la sala situacional.
- Límites departamentales: [juaneladio/peru-geojson](https://github.com/juaneladio/peru-geojson)
  (reemplazar por límites oficiales del INEI cuando sea posible).
