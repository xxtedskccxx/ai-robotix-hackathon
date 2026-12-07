# Guía y Guion para el Video de Presentación (2:30 – 3:30 min)

> **Nota de las reglas:** El video puede grabarse en **Español o Inglés** (ambos son evaluados exactamente igual) y subirse a YouTube (No listado / Público), Google Drive (con acceso "Cualquier persona con el enlace puede ver"), o directo en la galería Media del Writeup de Kaggle.

---

## Estructura Recomendada de Pantalla (OBS Studio / Loom / Zoom)

1. **0:00 – 0:30 | El Problema y Nuestra Filosofía ("Reproducir, No Resumir")**
   - *Mostrar en pantalla:* El diagrama Mermaid de `README.md`.
   - *Qué decir:*
     > "Hola jurado de AI Robotix. La mayoría de los sistemas con IA leen un PDF científico y lo resumen creyendo ciegamente en sus números, o peor aún, inventan citas. Yo construí **VERITAS**, un sistema autónomo de auditoría y reproducción científica en modo *Closed-World* (sin acceso a internet). Su regla de oro es simple: nunca confiar en un número que se puede recalcular desde los datos, nunca permitir una cita que no exista físicamente en el índice local, y nunca afirmar certeza cuando faltan datos primarios."

2. **0:30 – 1:20 | Arquitectura Técnica (Las 5 Ventajas Clave)**
   - *Mostrar en pantalla:* `veritas/indexer.py`, `veritas/sandbox.py`, y `veritas/citation_verifier.py`.
   - *Qué decir:*
     > "VERITAS funciona en 6 etapas:
     > Primero, un **Indexador Universal Determinista** que procesa los 45 MB y 36 archivos de prueba en 15 segundos: extrae páginas y líneas exactas de PDFs, renderiza las figuras para inspección visual multimodal, lee Excels gigantes de 24 MB y `.xls` antiguos en menos de 0.2 segundos usando Rust (`calamine`) detectando encabezados multi-fila, y abre archivos binarios `.rda` de R/Bioconductor directamente en Python sin siquiera necesitar R instalado.
     > Segundo, un **Motor Forense Cruzado** que compara hashes SHA-256, hashes por fila e IDs de pacientes entre todos los papers para atrapar estudios que reutilizan datos en secreto.
     > Tercero, un **Sandbox Estadístico Air-Gapped** donde el agente escribe y ejecuta scripts reales con `scipy`, `statsmodels` y `pandas` bloqueando cualquier conexión de red a nivel de socket para cumplir la Regla 6.b.
     > Cuarto, un **Adjudicador Anti-Circularidad** calibrado con `gemini-decision-1` que distingue datos crudos reales frente a simples extractos transcritos de tablas publicadas.
     > Y quinto, un **Escudo Determinista Anti-Citas Falsas** en Python puro que verifica cada archivo, corrige números de página impresos de revista al número real de página del PDF, y garantiza 0% de citas inventadas y resúmenes de máximo 150 palabras."

3. **1:20 – 2:15 | Demo en Vivo: Comando Único + Detección de Errores Reales y Plantados**
   - *Mostrar en pantalla:* Terminal corriendo `python review.py --input data/sample_collection --output outputs/sample_collection_run` (o la tabla final Rich + `outputs/synthetic_traps_run/full_review_report.md` y `outputs/sample_collection_run/full_review_report.md`).
   - *Qué decir:*
     > "Todo el sistema corre con un solo comando o notebook por apenas ~10 a 30 centavos de dólar por colección.
     > En nuestro benchmark sintético de trampas, VERITAS ejecutó `code/analyze_trial.py`, descubrió en la línea 6 un filtro que eliminaba a los no-respondedores inflando la tasa de éxito de 55% a 100%, marcó como *Cannot be assessed* el reclamo sin datos de Western blot, y detectó 30 filas de pacientes compartidas entre dos estudios.
     > Y en los 5 papers reales de Kaggle: recalculó en *CancerSEEK* la sensibilidad mediana (70.47%) y especificidad (99.14% en 812 controles), reprodujo en *Parsons 2008* exactamente los 685 genes mutados desde el binario `.rda` de Bioconductor excluyendo la muestra hipermutada `BR27P`, verificó las correcciones oficiales en *Meigs* y *Mathys*, y en *Strittmatter 1993* descubrió que el estadístico $Z = 2.44$ reportado no coincide con una prueba Z estándar de dos proporciones ($Z = 4.85$) y que la Tabla 1 suma 0.99."

4. **2:15 – 2:55 | Transparencia Científica: Nuestro Caso de Fallo Documentado**
   - *Mostrar en pantalla:* Sección 5 de `README.md` (`Documented Failure Case: nft.3 vs tangles.3`).
   - *Qué decir:*
     > "También documentamos con total transparencia dónde falló el sistema durante las pruebas: en *Mathys 2019* (Claim 3), el texto reporta una correlación mediana masculina con ovillos neurofibrilares (NFT) de `0.203`. En `supplementary_table_08.xls` existen dos variables distintas de ROSMAP para oligodendrocitos: `nft.3` en la fila 5 (`0.2038`, truncado a `0.203`) y `tangles.3` en la fila 6 (`0.1655`). Al caer al modelo ligero de respaldo, el agente asoció la frase 'neurofibrillary tangle' con `tangles.3` en vez de `nft.3`. Como la fila 6 sí existe literalmente en el Excel, nuestro verificador estructural la validó como cita real, mostrándonos la diferencia clave entre verificar existencia estructural y desambiguar variables clínicas abreviadas, lo cual mitigamos añadiendo verificación numérica estricta entre el reclamo y la celda citada. ¡Muchas gracias!"
