# Plan del flujo de embeddings

Estado: pasos 2-7 implementados y script del paso 8 escrito (2026-12-10); cargado en Neon y evaluado en Render (top-5 100 %). Revisado el 2026-12-10 contra los documentos de `knowledge/static/`.

## 1. Alcance

Pasar los documentos de `knowledge/static/` a vectores en Neon y recuperar, para cada pregunta,
los fragmentos más parecidos. Queda fuera: redactar la respuesta, vuelos y estado de sesión.

## 2. Decisiones

| Tema | Decisión |
|---|---|
| Embeddings | `gemini-embedding-2`, 768 dimensiones, sin respaldo (no se pueden mezclar vectores de modelos distintos) |
| Respuestas | `gemini-3.5-flash-lite`, respaldo `gemma-4-26b-a4b-it` |
| Base de datos | Neon (Postgres) con `pgvector`; variable `DATABASE_URL` |
| Distancia | Coseno (`<=>`); similitud = 1 - distancia. Vectores normalizados en el código |
| Coste | Solo capa gratuita, sin facturación activada |

Límites de la cuenta (AI Studio): embeddings 100 peticiones/min, 30.000 tokens/min, 1.000 peticiones/día.
La cuota diaria se comparte entre la ingesta y las preguntas de los usuarios (un `embed_query` por pregunta).

Volumen medido: 16 documentos, unas 63.000 palabras (~85.000 tokens), 727 encabezados y 235 filas de tabla.
Una ingesta completa son ~85.000 tokens: unos 3-4 minutos respetando 30.000 tokens/min.

## 3. Los dos flujos

```text
Ingesta (local, cuando cambian los documentos)
  .md -> limpiar -> trocear -> comparar hash -> embed_documents (por lotes) -> guardar en Neon

Consulta (en cada pregunta)
  pregunta -> embed_query -> buscar por coseno -> fragmentos (+ vecinos) + documento origen
```

## 4. Limpieza y troceado

Los `.md` no se modifican; la limpieza ocurre al cargar.

### Limpieza

- Separar la cabecera (Source, URL, Category, Subcategory, Language, Last reviewed, Content status) y guardarla
  como metadatos del documento. No se vectoriza.
- Quitar "Learn More", menús de enlaces y las URL dentro del texto (se conserva el texto del enlace).
- Deshacer los escapes de Markdown (`\*20%` -> `*20%`) y sustituir `<br>` por `, `.

### Troceado

- Cortar por encabezados. Cada fragmento guarda su ruta, por ejemplo `Checked Baggage Allowance > Domestic flights`.
- En los FAQ, el fragmento es la pregunta (`###`) **con todos sus sub-encabezados** (`####`). Ejemplo:
  en `baggage_faqs.md`, "What is the size limit…" incluye "Carry-on…" y "Checked…".
- Tamaño máximo orientativo: 500 tokens. Las secciones largas se parten por párrafos o elementos de lista,
  repitiendo la ruta de la sección.
- Tamaño mínimo: los encabezados sin texto (p. ej. `## Maharaja Club`) no generan fragmento; solo aportan su
  nombre a la ruta. Las secciones de menos de ~40 tokens que no son pares pregunta/respuesta se unen a la
  siguiente sección hermana.

### Tablas

Nunca sin su encabezado. Hay dos tipos:

- **Anchas** (muchas columnas, p. ej. la franquicia internacional de `checked_baggage_allowance.md`, 10 columnas):
  cada fila pasa a texto con el nombre de cada columna:
  `India -> Europe. Economy Value: 1 piece 23 kg; Economy Classic: ...`.
  Las celdas vacías se omiten; no se escribe "no disponible" ni nada que no esté en la tabla.
- **Largas y estrechas** (pocas columnas y muchas filas, p. ej. `excess_baggage.md`, 148 filas
  `Region | From | To | Currency | Charge`): las filas se **agrupan** (por región o de ~20 en 20) en una tabla
  Markdown con el encabezado repetido. Una fila por fragmento daría ~100 fragmentos casi idénticos que
  ocuparían todo el top-5.

Notas y condiciones de una tabla (p. ej. "*FBA < 25 kg -> solo 1 pieza"):

- Si la tabla queda en un fragmento, las notas van en él.
- Si se parte por filas o grupos, las notas cortas (< ~100 tokens) se añaden a cada parte; las largas forman su
  propio fragmento, que se recupera como vecino en la búsqueda (sección 8).

Antes de cargar, `--dry-run` muestra la cantidad de fragmentos y la distribución de tamaños (mínimo, mediana,
máximo) para revisar estas reglas. Estimación: entre 600 y 800 fragmentos.

## 5. Métodos de embedding (`app/services/embeddings.py`)

| Método | Entrada | Texto que se envía al modelo |
|---|---|---|
| `embed_documents(chunks)` | lista de fragmentos | `title: {título del documento} > {ruta} \| text: {contenido}` |
| `embed_query(question)` | pregunta | `task: search result \| query: {pregunta}` |

- Antes de implementar, comprobar en la documentación actual que `gemini-embedding-2` no admite `task_type`.
  Si no lo admite, la tarea va como prefijo en el texto (formato de la tabla); si lo admite, se usa
  `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`.
- `output_dimensionality=768`. Los vectores se **normalizan en el código** (norma 1) tanto en la ingesta como
  en la consulta: no está garantizado que el modelo los devuelva normalizados al recortar dimensiones.
- **Siempre por lotes** (hasta 100 textos por llamada): unas 8-10 peticiones por ingesta completa. Un texto por
  petición agotaría casi la cuota de 1.000 peticiones/día en una sola carga.
- En lotes, cada texto va en su propio objeto `Content`. Si se pasan como partes de uno solo,
  el modelo devuelve **un único** vector para todos.
- Reintentos con espera ante error 429 (`tenacity`) y pausas para no pasar de 30.000 tokens/min.
- Comprobar que llegan tantos vectores como textos y que cada uno tiene 768 valores.

En preguntas de seguimiento ("¿y en business?"), la pregunta se reescribe para que se entienda sola
antes de `embed_query`. Se implementa con el chat.

## 6. Base de datos

```text
documents
  id, path (único), title, source_url, category, subcategory, language,
  content_status, reviewed_at, content_hash, created_at, updated_at

document_chunks
  id, document_id (FK -> documents, ON DELETE CASCADE), chunk_index,
  section_path, content, token_count, content_hash, embedding vector(768), embedding_model,
  created_at
  único: (document_id, chunk_index)
```

- Cada fragmento queda vinculado a su documento, lo que permite citar la URL y borrar o actualizar por documento.
- `content` es el texto limpio que se pasa al LLM; `token_count` sirve para limitar el contexto (sobre todo con Gemma).
- `content_status` distingue copias literales de copias editadas para resolver contradicciones.
- Modelos ORM: `app/models/document.py` (nuevo) y `app/models/document_chunk.py`.
- Sin índice vectorial al principio: con menos de mil filas la búsqueda exacta es suficiente.
  Si crece, índice HNSW con `vector_cosine_ops`; con filtro por categoría, activar `hnsw.iterative_scan`
  (pgvector ≥ 0.8) para no devolver menos de `k` resultados.
- Fase 2 (búsqueda híbrida, sección 8): columna generada
  `search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', section_path || ' ' || content)) STORED`
  con índice GIN.

## 7. Actualizaciones (`scripts/ingest_documents.py`)

- El hash de cada fragmento cubre **el texto exacto que se envía al modelo** (prefijo incluido). Así, si cambia
  el formato del prefijo, los vectores se regeneran.
- El hash del documento cubre el `.md` completo: el documento se salta si no cambia ese hash ni los de sus
  fragmentos (con el modelo actual). Así, un cambio en las reglas de troceado también se aplica.
- Si cambia, en **una transacción por documento**:
  1. Leer los vectores existentes del documento como mapa `content_hash -> embedding`.
  2. Generar los vectores solo de los fragmentos cuyo hash (con el mismo `embedding_model`) no esté en el mapa.
  3. Borrar todos los fragmentos del documento y reinsertarlos con su nuevo `chunk_index`.
  No se actualiza por `chunk_index`: si se añade un fragmento en medio, los índices siguientes se desplazan.
- Documentos que ya no existen en `knowledge/static/`: se borran (sus fragmentos caen en cascada).
- Si se corta o se agota la cuota, al repetir continúa: los documentos ya guardados no cambian de hash.
- Opción `--dry-run`: escribe `data/chunks.jsonl` y un resumen de tamaños, sin llamar a la API ni tocar la base.
  Añadir `data/` a `.gitignore`.
- Se ejecuta a mano (local o `POST /admin/ingest` en el servidor), no durante el despliegue.

## 8. Búsqueda (`app/services/rag.py`)

`search(question, k=5, category=None)` devuelve contenido, ruta, URL del documento y similitud.

- Filtro por categoría opcional (los documentos de Maharaja Club son gran parte del texto).
- Umbral mínimo de similitud: se fija con la evaluación (paso 8), usando preguntas con y sin respuesta, no de
  antemano. Las similitudes de Gemini suelen quedar en un rango estrecho. Por debajo, el bot dice que no tiene el dato.
- Fragmentos vecinos: para los mejores resultados se añaden `chunk_index ± 1` del mismo documento si
  comparten sección (tablas partidas, notas, secciones largas).
- Quitar duplicados: si dos resultados tienen contenido casi idéntico (p. ej. `baggage_faqs` y
  `checked_baggage_allowance`), se queda el de mayor similitud.
- Con el respaldo Gemma (16.000 tokens/min), usar 3 fragmentos en lugar de 5 y limitar por `token_count`.
- Fase 2: búsqueda híbrida. Vector + texto completo (`tsvector`) fusionados con RRF (Reciprocal Rank Fusion).
  Mejora términos exactos como Kirpan, OneVasco, PNR, nombres de tarifas o países en tablas. Se activa si la
  evaluación muestra fallos en ese tipo de preguntas.

## 9. Pasos

| # | Paso | Archivos | Hecho cuando |
|---|---|---|---|
| 0 | Resolver la conexión a Neon (ver abajo) | `.env` | Responde un `SELECT 1` |
| 1 | ~~Commit de los documentos~~ (hecho) | `knowledge/static/` | Árbol limpio |
| 2 | Configuración | `app/core/config.py`, `.env.example` | Lee clave, URL, modelos y dimensiones |
| 3 | Limpieza y troceado | `app/services/chunking.py`, `scripts/ingest_documents.py` | `--dry-run` revisado a mano, con la distribución de tamaños |
| 4 | Modelos y migración | `app/core/db.py`, `app/models/`, `migrations/` | `CREATE EXTENSION vector` y dos tablas en Neon |
| 5 | Métodos de embedding | `app/services/embeddings.py` | Pruebas con la API simulada (lotes, normalización, recuento de vectores) |
| 6 | Carga | script de ingesta | Una segunda ejecución no genera ningún vector |
| 7 | Búsqueda | `app/services/rag.py` | Devuelve fragmentos con su URL, vecinos y sin duplicados |
| 8 | Evaluación | `evals/run_eval.py` | Ver abajo |
| 9 | Búsqueda híbrida (opcional) | migración + `rag.py` | Mejora el resultado del paso 8 en preguntas de términos exactos |

Detalles del paso 4:

- `migrations/env.py` debe leer `DATABASE_URL`, apuntar `target_metadata` a los modelos e importar
  `pgvector.sqlalchemy`; `script.py.mako` también debe importarlo para que las migraciones generadas
  reconozcan el tipo `Vector`.
- La primera migración ejecuta `CREATE EXTENSION IF NOT EXISTS vector` **antes** de crear las tablas.

Criterios del paso 8:

- 30-40 preguntas: al menos una por documento, varias sobre filas concretas de tablas, en inglés y en hindi.
- Preguntas de seguimiento ("¿y en business?") para probar la reescritura.
- ~10 preguntas sin respuesta en los documentos (o fuera de tema) para fijar el umbral.
- Métricas: acierto en el top-5 (objetivo ≥ 90 %), MRR (posición media del fragmento correcto) y latencia de
  `search`. Las preguntas sin respuesta deben quedar por debajo del umbral.

## 10. Conexión a Neon

Pruebas del 2026-12-10 desde el equipo local:

Formato para la aplicación:

```text
DATABASE_URL=postgresql+asyncpg://USUARIO:CONTRASEÑA@HOST-pooler.REGION.aws.neon.tech/neondb?ssl=require
```

- Respecto a la cadena original de Neon: `postgresql://` pasa a `postgresql+asyncpg://`, `sslmode=require`
  pasa a `ssl=require` y se elimina `channel_binding=require`, que `asyncpg` no admite (`TypeError`).
- Para las migraciones conviene el host directo (sin `-pooler`).
- **Pendiente:** desde el equipo local la conexión se corta (`WinError 10054`) en el primer mensaje a
  Postgres, antes de TLS y de enviar usuario o contraseña. No depende de la cadena. Probar desde otra red
  o con VPN y revisar cortafuegos y antivirus.

`migrations/env.py` todavía tiene `target_metadata = None` y no lee `DATABASE_URL`; se ajusta en el paso 4.
