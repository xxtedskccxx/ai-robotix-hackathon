# Guia para Grabar tu Video de Presentacion (2:30 a 3:30 min)

> **Consejo clave para que se note 100% tuyo y natural:** Habla con tus propias palabras como ingeniero explicando decisiones reales de codigo, mostrando tu terminal y abriendo los archivos reales en pantalla (no leas como locutor comercial). Puedes grabarlo en espanol o ingles.

---

## Escaleta Practica por Pantalla

### 1. El enfoque tecnico (0:00 - 0:35)
- **Pantalla:** `README.md` abierto en el diagrama del pipeline.
- **Idea central para explicar:**
  - El problema real al revisar papers con IA es que un modelo leyendo solo el PDF repite los numeros de los autores, acepta tablas resumidas como si fueran datos crudos y confunde el numero de pagina impreso de la revista con la pagina del PDF.
  - Por eso construiste un pipeline en modo cerrado (sin internet, cumpliendo la Regla 6.b) que separa la verificacion determinista en Python del recalculo estadistico en un sandbox.

### 2. Recorrido rapido por tus 4 modulos clave (0:35 - 1:35)
- **Pantalla:** Muestra brevemente `veritas/indexer.py`, `veritas/stats_forensics.py`, `veritas/sandbox.py` y `veritas/citation_verifier.py`.
- **Puntos concretos que demuestran dominio:**
  1. **`indexer.py`:** Valida cabeceras `%PDF-` (para detectar paginas HTML o CAPTCHAs guardadas como `.pdf`), renderiza paginas con figuras a PNG, lee Excels de 24 MB y `.xls` viejos en menos de 0.2s con `calamine` detectando encabezados de varias filas con letras de columna `A..Z`, y lee archivos binarios `.rda` de R directamente en Python con `rdata` sin necesitar R instalado.
  2. **`stats_forensics.py`:** Antes de llamar al modelo, corre un escaneo estilo `statcheck` que recalcula valores $p$ a partir de estadisticos $Z$ y $t$, verifica intervalos de confianza al 95%, porcentajes `k/N`, sumas de frecuencias y bloques de valores constantes repetidos.
  3. **`sandbox.py`:** El agente escribe y ejecuta codigo Python real (`scipy.stats`, `statsmodels`, `pandas`) bloqueando sockets de red externos para garantizar aislamiento total.
  4. **`citation_verifier.py`:** Verifica que cada archivo citado exista, ajusta folios de revista al indice 1-based real del PDF, corta cualquier resumen a maximo 150 palabras, e impone una regla anti-circularidad en codigo: si un reclamo estadistico solo se apoya en un CSV transcrito de una tabla publicada (`published_summary_extract`) sin datos individuales crudos, el veredicto se limita automaticamente a `Partially supported`.

### 3. Resultados reales que encontro el sistema (1:35 - 2:25)
- **Pantalla:** Muestra la terminal con `python review.py --input data/sample_collection --output outputs/sample_collection_run` y abre un par de dossiers en `outputs/`.
- **Ejemplos concretos para mencionar:**
  - En el set de pruebas con errores plantados, ejecuto `code/analyze_trial.py` y atrapo en la linea 6 un filtro que borraba a los no-respondedores del grupo tratado (inflando 55% a 100%), marco `Cannot be assessed` donde no habia datos de Western blot, y detecto 30 pacientes repetidos entre dos estudios con archivos renombrados.
  - En los 5 papers de Kaggle (costo total ~10 a 15 centavos de dolar): en *CancerSEEK* recalculo sensibilidad (70.5%), especificidad (99.14% en 812 controles) y demostro que agrupando esofago y estomago en la clase `Upper GI` de la Tabla S8 se reproduce exactamente el 63% y 83% de localizacion; en *Parsons 2008* reprodujo desde el archivo `.rda` exactamente los 685 genes mutados al excluir la muestra hipermutada `BR27P`; y en *Strittmatter 1993* detecto que la Tabla 1 de controles suma 0.99 y que una prueba $Z$ estandar de dos proporciones da $Z = 4.85$ en lugar del $Z = 2.44$ reportado.

### 4. El caso real donde fallo el sistema y por que (2:25 - 3:05)
- **Pantalla:** Seccion `Documented Failure Case` del `README.md`.
- **Explicacion honesta:**
  - En *Mathys 2019* (Claim 3), el paper reporta una correlacion mediana en hombres con ovillos neurofibrilares (`NFT`) de `0.203`. En `supplementary_table_08.xls` (hoja `S8`) hay dos filas distintas de ROSMAP para oligodendrocitos: `nft.3` en la fila 5 (`0.2038`, truncado a `0.203`) y `tangles.3` en la fila 6 (`0.1655`).
  - Cuando la corrida cayo al modelo ligero de respaldo por cuota diaria, asocio la palabra en ingles *"tangle"* con `tangles.3` (fila 6) en vez de `nft.3` (fila 5) y aun asi marco el reclamo como soportado.
  - Como la fila 6 y el numero `0.1655` existen de verdad en el archivo `.xls`, el verificador estructural confirmo que la cita no era inventada. Eso dejo clara la diferencia entre verificar existencia estructural y desambiguar nombres abreviados de variables clinicas cuando el diccionario de variables esta fuera del paquete local, y por eso agregaste validacion explicita de igualdad numerica entre el reclamo y la celda citada.
