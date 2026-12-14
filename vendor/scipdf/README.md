# Hybrid Structure-Aware Chunking v7

Гибридный пайплайн для преобразования научных PDF-статей в структурированные, трассируемые и пригодные для последующего извлечения клинических доказательств чанки.

Проект решает задачу **подготовки PDF и chunking**, а не извлечения evidence cards как такового. На выходе формируется набор фрагментов с привязкой к исходному документу, страницам, научным разделам, блокам и предложениям. Эти данные предназначены для следующего этапа: извлечения клинических утверждений, цитат, числовых параметров и формирования evidence cards.

---

## 1. Что делает проект

Пайплайн выполняет полный путь:

```text
PDF
 ↓
проверка native text layer
 ↓
PaddleOCR / PP-StructureV3
 ↓
нормализация PDF при необходимости
 ↓
GROBID
 ↓
Page Fusion
 ↓
structured.json
 ↓
Hybrid Structure-Aware Chunking
 ↓
post-processing
 ↓
JSONL / TXT / Markdown / QA reports
```

В результате обычный научный PDF с текстом, несколькими колонками, таблицами, рисунками и библиографией превращается в машинно-читаемое представление, в котором сохраняется происхождение каждого фрагмента.

Основные задачи проекта:

- извлечение текста из born-digital PDF;
- OCR fallback для страниц с плохим или отсутствующим текстовым слоем;
- обнаружение таблиц, рисунков и layout-областей;
- восстановление научных разделов статьи;
- корректный reading order для многоколоночной верстки;
- реконструкция таблиц с использованием native PDF geometry;
- фильтрация колонтитулов и layout-noise;
- восстановление предложений, разорванных layout-границами или страницами;
- разбиение текста на evidence-oriented чанки;
- сохранение трассируемости до PDF-страницы и исходных блоков;
- формирование технических отчетов о качестве обработки.

---

## 2. В чем заключается гибридный подход

Гибридность используется на двух уровнях.

### 2.1. Гибридный preprocessing PDF

Один инструмент не решает все задачи разбора научного PDF одинаково хорошо, поэтому проект объединяет три источника информации:

```text
PyMuPDF
  → native text
  → координаты слов

PaddleOCR / PP-StructureV3
  → визуальный layout
  → таблицы
  → изображения
  → OCR fallback

GROBID
  → metadata
  → научные разделы
  → абзацы
  → предложения
  → библиография
```

Затем данные объединяются в слое **Page Fusion**:

```text
                         Paddle
                 визуальная структура
                        ╲
                         ╲
PyMuPDF ─────────── PAGE FUSION ─────────── GROBID
native text                                научная структура
+ coordinates
```

Упрощенно распределение ответственности выглядит так:

- **Paddle** отвечает прежде всего за вопрос: «где находится объект и к какому визуальному типу он относится?»;
- **PyMuPDF** дает наиболее точный native-текст и координаты для born-digital PDF;
- **GROBID** отвечает за научную структуру публикации: sections, metadata и sentence units.

Именно объединение этих представлений формирует `structured.json` — канонический вход для chunking.

### 2.2. Гибридный chunking

Hybrid v7 является **structure-first** алгоритмом. Научная структура документа определяет допустимые границы, а семантика используется как дополнительный мягкий сигнал внутри одного структурного сегмента.

```text
section / table / figure / references / front matter
                       ↓
                 HARD boundaries
                       ↓
              paragraph-like units
                       ↓
        sentence-safe split больших блоков
                       ↓
      semantic similarity + topic-transition cues
                       ↓
             target ≈ 400 tokens
                       ↓
              evidence-sized chunks
```

То есть embeddings не заменяют структуру статьи. Они помогают выбрать более удачное место разбиения **внутри одного раздела**.

---

## 3. Главное отличие Hybrid от Semantic

В Hybrid v7:

```text
структура документа → главный механизм
семантика           → soft signal
```

Научные разделы, таблицы и рисунки являются жесткими границами. Семантическая близость соседних текстовых единиц используется только для выбора удобной границы внутри текущего section.

В отдельном Semantic-проекте логика обратная:

```text
семантическая близость → главный механизм
section                → контекст / metadata
```

Поэтому обе стратегии можно сравнивать на одном и том же `structured.json`.

---

## 4. Алгоритм Hybrid v7

Для обычного prose chunking используются следующие правила.

### Hard boundaries

Chunk никогда не должен механически пересекать:

- смену научного раздела;
- таблицу;
- рисунок;
- bibliography / references;
- уверенно определенный front matter.

### Soft boundaries

Внутри одного section учитываются:

- границы абзацев;
- границы sentence groups;
- снижение semantic similarity;
- topic-transition phrases;
- приближение к целевому размеру chunk.

### Sentence safety

Большие блоки разбиваются только по известным границам предложений. Если встречается одно патологически длинное предложение, система предпочитает оставить его целиком даже при превышении `max_tokens`, а не разрезать клиническое утверждение посередине.

### Размеры по умолчанию

```text
target_tokens = 400
min_tokens    = 180
max_tokens    = 650
```

Дополнительно используется мягкий предел примерно `1.3 × target`, который не дает системе без необходимости создавать очень длинные chunks, если ранее существует безопасная граница.

Важно: `token_count_estimate` — это **детерминированная оценка**, а не tokenizer конкретной LLM. Сейчас количество токенов приблизительно вычисляется как число слов/знаков пунктуации × `1.15`.

---

## 5. Типы выходных chunks

Проект использует пять типов:

| `chunk_type` | Назначение | Для downstream evidence extraction |
|---|---|---|
| `text` | Основной научный prose | Да |
| `table` | Структурированная таблица | Да, с учетом verification metadata |
| `figure` | Рисунок и прикрепленная подпись | По умолчанию нет |
| `references` | Список литературы | Нет |
| `front_matter` | Авторы, affiliations, journal metadata и т. п. | Нет |

Для специальных chunks в metadata сохраняется поле `downstream_extraction`.

---

## 6. Архитектура проекта

```text
paddle_grobid_hybrid_structure_chunking_v7/
│
├── src/
│   └── scipdf_chunks/
│       ├── cli.py
│       ├── models.py
│       ├── utils.py
│       ├── text_quality.py
│       ├── paddle_adapter.py
│       ├── normalize_pdf.py
│       ├── grobid.py
│       ├── tei.py
│       ├── augment.py
│       ├── preparation.py
│       ├── semantic_boundary.py
│       ├── chunking_common.py
│       ├── postprocess.py
│       ├── export.py
│       └── chunkers/
│           └── hybrid.py
│
├── data/
│   ├── input/
│   ├── intermediate/
│   └── output/
│
├── scripts/
│   ├── prepare_selected_corpus.py
│   └── regression_check_two_articles.py
│
├── tests/
├── docker-compose.yml
├── pyproject.toml
├── .env.example
├── ARCHITECTURE.md
├── EXPERIMENT.md
├── CHANGELOG_V6.md
├── CHANGELOG_V7.md
├── selected_corpus_manifest.csv
└── README.md
```

### Основные модули

`cli.py` — команды `scipdf-chunks`.

`text_quality.py` — оценка качества native text layer PDF.

`paddle_adapter.py` — запуск PP-StructureV3 и преобразование результатов Paddle во внутренние структуры проекта.

`normalize_pdf.py` — создание searchable PDF для страниц, которым нужен OCR fallback.

`grobid.py` — клиент для GROBID.

`tei.py` — разбор GROBID TEI XML.

`augment.py` — Page Fusion: объединение native PDF geometry, Paddle и GROBID; reading order; таблицы; figures; deduplication; coverage QA.

`preparation.py` — orchestration всего preprocessing.

`semantic_boundary.py` — semantic scorer для Hybrid soft boundaries.

`chunkers/hybrid.py` — основной алгоритм Hybrid v7.

`postprocess.py` — финальная проверка sentence boundaries, tiny continuation merge и noise filtering.

`export.py` — экспорт JSONL, TXT, Markdown и статистики.

---

## 7. Требования

Рекомендуемая среда:

- Windows 10/11;
- Python `3.11+`;
- Docker Desktop;
- CPU-режим поддерживается;
- интернет нужен при первом скачивании Docker image, Paddle models и SentenceTransformer model, если они еще не находятся в локальном кеше.

Проект фиксирует:

```text
PaddlePaddle == 3.2.0
```

Это сделано из-за проблем совместимости PP-StructureV3 с некоторыми Windows CPU конфигурациями на PaddlePaddle 3.3.x.

GROBID запускается через Docker image:

```text
grobid/grobid:0.9.1-crf
```

---

## 8. Установка

Откройте PowerShell в корневой папке Hybrid-проекта.

Создайте виртуальное окружение:

```powershell
python -m venv .venv
```

Активируйте его:

```powershell
.\.venv\Scripts\Activate.ps1
```

Установите проект, dev dependencies и Paddle:

```powershell
pip install -e ".[dev,paddle]"
```

После установки должна появиться команда:

```powershell
scipdf-chunks --help
```

---

## 9. Запуск GROBID

Запустите Docker Desktop, затем в папке проекта:

```powershell
docker compose up -d
```

Проверьте контейнер:

```powershell
docker compose ps
```

Проверить GROBID и Paddle можно одной командой:

```powershell
scipdf-chunks health --check-paddle
```

Ожидаемый результат:

```text
GROBID: OK
PaddleOCR import: OK; PaddlePaddle=3.2.0
```

Если GROBID недоступен, preprocessing не запускается.

---

## 10. Подготовка входных PDF

Поместите статьи в:

```text
data/input/
```

Проверить список PDF:

```powershell
Get-ChildItem .\data\input -Filter "*.pdf"
```

Можно передать и один конкретный PDF вместо каталога.

---

## 11. Проверка native text layer

Перед полным запуском можно отдельно проверить качество текстового слоя:

```powershell
scipdf-chunks inspect .\data\input\article.pdf
```

Для каждой страницы выводятся:

- число native characters;
- доля буквенно-цифровых символов;
- replacement character ratio;
- итоговый признак `good_text_layer`.

Пороговые значения по умолчанию:

```text
min_chars             = 120
min_alnum_ratio       = 0.55
max_replacement_ratio = 0.03
```

---

## 12. Полный preprocessing: `prepare`

Для рекомендуемого режима запустите Paddle на всех страницах:

```powershell
scipdf-chunks prepare `
  .\data\input `
  -i .\data\intermediate `
  --paddle-mode all
```

### Что делает `--paddle-mode all`

PP-StructureV3 анализирует все страницы, даже если native text layer уже хороший. Это необходимо не только для OCR, но и для:

- layout detection;
- таблиц;
- figures;
- геометрии страницы;
- Page Fusion.

Поддерживаются режимы:

```text
all       → Paddle анализирует все страницы
bad-only  → Paddle запускается только на страницах с плохим native text layer
off       → Paddle отключен
```

Для основного эксперимента рекомендуется `all`.

### Если oneDNN/MKLDNN вызывает ошибку

На некоторых Windows CPU системах используйте:

```powershell
scipdf-chunks prepare `
  .\data\input `
  -i .\data\intermediate `
  --paddle-mode all `
  --disable-mkldnn
```

---

## 13. Что создается в `data/intermediate`

После `prepare` структура будет примерно такой:

```text
data/intermediate/
├── normalized_pdf/
│   └── doc_XXXXXXXXXXXX.pdf
├── paddle/
│   └── doc_XXXXXXXXXXXX/
│       ├── page_0001.json
│       ├── page_0002.json
│       └── crops/
├── tei/
│   └── doc_XXXXXXXXXXXX.tei.xml
├── structured/
│   └── doc_XXXXXXXXXXXX.json
└── prep_report.json
```

`document_id` вычисляется из SHA-256 содержимого PDF и не зависит от имени файла.

### `normalized_pdf/`

PDF после OCR-normalization для страниц, где это понадобилось.

### `paddle/`

Сохраненные результаты PP-StructureV3, включая layout и assets.

### `tei/`

Исходный TEI XML от GROBID.

### `structured/`

Главный промежуточный формат после Page Fusion. Именно он используется chunker'ом.

### `prep_report.json`

Технический отчет preprocessing: Paddle pages, OCR pages, tables, figures, coverage, warnings, errors и timing.

---

## 14. Chunking

После успешного `prepare` запустите:

```powershell
scipdf-chunks chunk `
  .\data\intermediate `
  -o .\data\output
```

Значения v7 по умолчанию:

```text
target_tokens = 400
min_tokens    = 180
max_tokens    = 650
semantic_mode = auto
```

Явно указать параметры можно так:

```powershell
scipdf-chunks chunk `
  .\data\intermediate `
  -o .\data\output `
  --target-tokens 400 `
  --min-tokens 180 `
  --max-tokens 650 `
  --semantic-mode auto
```

---

## 15. Semantic soft-boundary modes в Hybrid

Hybrid поддерживает четыре режима.

### `auto` — рекомендуемый

```powershell
--semantic-mode auto
```

Система пытается использовать:

```text
sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
```

Если модель невозможно инициализировать, автоматически используется deterministic TF-IDF cosine fallback.

Фактически использованный метод записывается в `run_report.json`:

```json
{
  "semantic_boundary_method": "sentence_transformer",
  "semantic_boundary_fallback_reason": null
}
```

или, например:

```json
{
  "semantic_boundary_method": "lexical_tfidf",
  "semantic_boundary_fallback_reason": "..."
}
```

### `embedding`

```powershell
--semantic-mode embedding
```

SentenceTransformer обязателен. Если модель не загрузилась или не инициализировалась, команда завершится ошибкой.

### `lexical`

```powershell
--semantic-mode lexical
```

Используется только TF-IDF cosine similarity. Это полезно для воспроизводимого offline fallback и ablation.

### `off`

```powershell
--semantic-mode off
```

Семантический soft signal полностью отключается. Остаются structural rules и size objective.

Это полезный ablation для эксперимента:

```text
Hybrid structure-only
vs
Hybrid structure + semantic soft boundaries
```

---

## 16. Полный запуск одной командой

Команда `process` объединяет preprocessing и chunking:

```powershell
scipdf-chunks process `
  .\data\input `
  -i .\data\intermediate `
  -o .\data\output `
  --paddle-mode all
```

Для отладки и экспериментов обычно удобнее выполнять `prepare` и `chunk` отдельно, потому что `intermediate` можно повторно использовать без нового OCR/GROBID запуска.

---

## 17. Полный чистый перезапуск

Если нужно полностью пересоздать preprocessing и chunks:

```powershell
docker compose up -d

scipdf-chunks health --check-paddle

Remove-Item ".\data\intermediate" `
  -Recurse `
  -Force `
  -ErrorAction SilentlyContinue

Remove-Item ".\data\output" `
  -Recurse `
  -Force `
  -ErrorAction SilentlyContinue

scipdf-chunks prepare `
  .\data\input `
  -i .\data\intermediate `
  --paddle-mode all

scipdf-chunks chunk `
  .\data\intermediate `
  -o .\data\output
```

В PowerShell после символа продолжения строки `` ` `` не должно быть пробела.

---

## 18. Повторный chunking без Paddle и GROBID

Если `structured/*.json` уже корректен, повторный preprocessing не нужен.

Например после изменения параметров chunking:

```powershell
scipdf-chunks chunk `
  .\data\intermediate `
  -o .\data\output_new `
  --target-tokens 400 `
  --min-tokens 180 `
  --max-tokens 650
```

Это самый быстрый способ экспериментировать с chunking.

---

## 19. `rebuild-structured`: повторный Page Fusion без OCR/GROBID

Если изменилась merge / reading-order / table reconstruction логика, но Paddle JSON, normalized PDF и GROBID TEI уже сохранены, можно пересобрать только `structured.json`:

```powershell
scipdf-chunks rebuild-structured .\data\intermediate
```

После этого повторно выполните chunking:

```powershell
scipdf-chunks chunk `
  .\data\intermediate `
  -o .\data\output
```

Это значительно быстрее полного `prepare`.

---

## 20. Совместное использование intermediate с Semantic-проектом

Для корректного эксперимента Hybrid и Semantic должны получать один и тот же preprocessing.

При работе из общего bundle рекомендуется:

```text
PDF
 ↓
shared_intermediate
 ↙             ↘
Hybrid        Semantic
 ↓              ↓
results       results
```

Например preprocessing выполняется один раз:

```powershell
scipdf-chunks prepare `
  .\data\input `
  -i ..\shared_intermediate `
  --paddle-mode all
```

Hybrid:

```powershell
scipdf-chunks chunk `
  ..\shared_intermediate `
  -o ..\results_hybrid
```

Semantic использует тот же `shared_intermediate`.

Это исключает влияние разных результатов OCR, Paddle или GROBID на сравнение chunking strategies.

---

## 21. Выходные файлы

После chunking:

```text
data/output/
├── chunks/
│   ├── doc_XXXXXXXXXXXX.jsonl
│   └── doc_XXXXXXXXXXXX.txt
├── markdown/
│   └── doc_XXXXXXXXXXXX.md
├── quality/
│   └── doc_XXXXXXXXXXXX.discarded.jsonl
└── run_report.json
```

### JSONL

Главный машинный формат для downstream.

Каждая строка — отдельный chunk, например:

```json
{
  "chunk_id": "doc_b224f18cfb77_hyb_0012_1234abcd",
  "document_id": "doc_b224f18cfb77",
  "strategy": "hybrid_structure_aware",
  "chunk_type": "text",
  "chunk": "All 20 fractures united and consolidated...",
  "context_before": "...",
  "context_after": "...",
  "section_path": ["RESULTS"],
  "pages": [4],
  "source_block_ids": ["..."],
  "source_sentence_ids": ["..."],
  "token_count_estimate": 286,
  "char_count": 1240,
  "metadata": {}
}
```

### Основные поля

`chunk_id` — стабильный ID конкретного chunk в рамках результата.

`document_id` — стабильный ID PDF по содержимому файла.

`strategy` — использованная стратегия chunking.

`chunk_type` — `text`, `table`, `figure`, `references` или `front_matter`.

`chunk` — содержимое, которое может быть передано в downstream модель.

`context_before` / `context_after` — вспомогательный контекст соседних фрагментов без необходимости физически дублировать основной текст между chunks.

`section_path` — научный раздел документа.

`pages` — исходные PDF-страницы.

`source_block_ids` — блоки `structured.json`, из которых построен chunk.

`source_sentence_ids` — более точная трассировка до sentence units.

`token_count_estimate` — приблизительный размер.

`metadata` — диагностические и структурные сведения.

---

## 22. Таблицы

Таблицы являются атомарными chunks и не разбиваются обычным text chunker'ом.

Для born-digital PDF проект может использовать native PDF coordinates для исправления ошибок Paddle table schema. Например если PP-Structure ошибочно объединил две соседние колонки, Page Fusion может восстановить их по устойчивым x-coordinate clusters.

В metadata таблицы могут присутствовать:

```text
verification_status
automatic_quality
paddle_column_count
native_inferred_column_count
schema_conflict
fill_ratio
orphan_numeric_rows
table_data
```

Факт обнаружения таблицы не равен факту полной верификации ее содержимого. Подозрительные таблицы должны передаваться в дальнейший pipeline с учетом `verification_status`.

---

## 23. Figures и captions

Рисунок сохраняется как `chunk_type="figure"`.

Короткая подпись по возможности прикрепляется к figure chunk:

```text
<figure representation>

Caption: Diagram of internal fixation...
```

Подпись не должна становиться отдельным tiny text chunk.

По умолчанию:

```json
"downstream_extraction": false
```

поскольку текущий проект не выполняет медицинскую интерпретацию изображений.

---

## 24. References и front matter

Bibliography экспортируется отдельно:

```json
"chunk_type": "references"
```

а авторы, affiliations и другой уверенно классифицированный служебный материал могут экспортироваться как:

```json
"chunk_type": "front_matter"
```

Оба типа имеют:

```json
"downstream_extraction": false
```

Это предотвращает попадание списка литературы и издательской информации в обычный поток извлечения клинических утверждений.

---

## 25. `prep_report.json`

`data/intermediate/prep_report.json` описывает preprocessing.

Для каждого документа в нем могут присутствовать:

```text
status
pages
good_text_pages
bad_text_pages
paddle_attempted_pages
paddle_success_pages
paddle_failed_pages
ocr_replaced_pages
tables
figures
replacement_pages
page_coverage
low_coverage_pages
warning_coverage_pages
duplicates_removed
figures_downgraded_to_text
marginal_boilerplate_removed
continuation_blocks_merged
floating_asset_sentence_repairs
tables_needing_review
timing_seconds
```

`page_coverage` является QA-показателем полноты представления native PDF text в `structured.json`. Это **не медицинская accuracy** и не evidence Recall.

---

## 26. `run_report.json`

`data/output/run_report.json` описывает chunking.

На верхнем уровне:

```json
{
  "strategy": "hybrid_structure_aware",
  "semantic_boundary_method": "sentence_transformer",
  "semantic_boundary_fallback_reason": null,
  "documents": [],
  "errors": []
}
```

Для каждого документа рассчитываются, среди прочего:

```text
chunks
text_chunks
tables
figures
references_chunks
front_matter_chunks
tables_needing_review
text_tokens_mean
text_tokens_median
text_tokens_max
text_chunks_over_target
text_chunks_over_max
semantic_boundary_chunks
chunking_seconds
postprocess
```

`text_chunks_over_max` в нормальной ситуации должен быть `0`. Исключение возможно для единичного исходного предложения, которое само превышает лимит: предложение намеренно не разрезается посередине.

---

## 27. Post-processing

После Hybrid chunking выполняется консервативный финальный проход.

Он:

- удаляет очевидный короткий OCR/layout noise;
- сохраняет удаленный шум в `quality/*.discarded.jsonl`;
- восстанавливает очевидные sentence continuations между соседними text chunks;
- объединяет tiny fragments, если они являются продолжением соседнего текста;
- не пересекает таблицы и figures.

В `run_report.json` блок `postprocess` может содержать:

```text
input_chunks
output_chunks
sentence_boundary_repairs
tiny_continuation_merges
discarded_noise_chunks
tiny_chunk_count_after
tiny_chunk_ratio_after
```

---

## 28. Регрессионная проверка на двух диагностических статьях

В проект включен:

```text
scripts/regression_check_two_articles.py
```

Он проверяет ранее обнаруженные классы ошибок на `26438.pdf` и `588.pdf`, в том числе:

- сохранение строк русской таблицы;
- разделение колонок Table I в `588.pdf`;
- корректность ключевых строк Table II;
- отсутствие известных mid-sentence chunk starts;
- восстановление RESULTS sentence;
- two-column reading order;
- удаление running headers/footers;
- разделение references и evidence prose;
- лимит `<=650` для обычных evidence text chunks;
- прикрепление figure captions.

Запуск:

```powershell
python .\scripts\regression_check_two_articles.py `
  .\data\output `
  --strict
```

`--strict` завершает команду с ненулевым кодом, если хотя бы одна проверка не прошла.

---

## 29. Unit tests

Запустить тесты проекта:

```powershell
python -m pytest -q
```

Тесты охватывают preprocessing, TEI parsing, geometry merge, table lattice, reading order и hierarchical chunking.

---

## 30. Подготовка выбранного учебного корпуса

Если используется исходный архив учебных статей, можно автоматически извлечь заранее выбранный набор PDF:

```powershell
python .\scripts\prepare_selected_corpus.py "C:\path\to\Статьи.zip"
```

Скрипт использует SHA-256 из:

```text
selected_corpus_manifest.csv
```

поэтому не зависит от кодировки имен файлов внутри ZIP.

---

## 31. Переменные окружения

Пример находится в `.env.example`:

```text
GROBID_URL=http://localhost:8070
PADDLE_MODE=all
PADDLE_RECOGNITION_MODEL=cyrillic_PP-OCRv5_mobile_rec
PADDLE_DEVICE=cpu
PDF_DPI=220
TEXT_MIN_CHARS=120
TEXT_MIN_ALNUM_RATIO=0.55
TEXT_MAX_REPLACEMENT_RATIO=0.03
```

CLI options имеют приоритет над значениями по умолчанию/окружения там, где соответствующая опция предусмотрена командой.

---

## 32. Типичные проблемы

### `GROBID: unavailable`

Проверьте Docker Desktop:

```powershell
docker compose up -d
docker compose ps
```

При необходимости:

```powershell
docker compose logs grobid
```

GROBID должен быть доступен по умолчанию на:

```text
http://localhost:8070
```

### Paddle импортируется, но падает во время обработки

Убедитесь, что используется:

```text
PaddlePaddle 3.2.0
```

Проверка:

```powershell
python -c "import paddle; print(paddle.__version__)"
```

Если проблема связана с oneDNN/MKLDNN:

```powershell
scipdf-chunks prepare `
  .\data\input `
  -i .\data\intermediate `
  --paddle-mode all `
  --disable-mkldnn
```

### `No structured JSON found`

Сначала выполните:

```powershell
scipdf-chunks prepare ...
```

либо проверьте наличие:

```text
data/intermediate/structured/*.json
```

### SentenceTransformer не загрузился

В `--semantic-mode auto` Hybrid автоматически перейдет на `lexical_tfidf`.

Проверьте:

```text
run_report.json
```

поля:

```text
semantic_boundary_method
semantic_boundary_fallback_reason
```

Если embeddings обязательны для конкретного эксперимента, используйте:

```powershell
--semantic-mode embedding
```

Тогда ошибка не будет скрыта fallback'ом.

---

## 33. Что считать успешным результатом

Перед downstream evidence extraction рекомендуется проверить минимум следующее:

```text
prep_report.json:
- нет массовых paddle_failed_pages
- low_coverage_pages пуст или объясним
- tables_needing_review проверены

run_report.json:
- errors пуст
- text_chunks_over_max = 0
- размеры text chunks разумны
- references отделены
- semantic_boundary_method известен

regression checker:
- diagnostic checks проходят
```

Дополнительно необходимо визуально проверить несколько PDF разных типов:

- обычная одноколоночная статья;
- двухколоночная статья;
- статья с таблицами;
- статья с рисунками;
- русскоязычная статья;
- длинный обзор / guideline.

---

## 34. Ограничения

Текущая версия не гарантирует идеальный разбор любого PDF.

Особенно сложными остаются:

- сканы низкого качества;
- нестандартная журнальная верстка;
- таблицы со сложными объединенными ячейками;
- графики и изображения, содержание которых отсутствует в текстовом слое;
- математические формулы;
- документы с крайне нестандартным reading order.

Кроме того:

- `token_count_estimate` не равен tokenizer конкретной LLM;
- `page_coverage` не является медицинской accuracy;
- `automatic_quality="high"` для таблицы не заменяет экспертную проверку критичных числовых данных;
- программа пока не формирует клинические рекомендации и evidence cards — она готовит надежный источник для следующего этапа.

---

## 35. Роль проекта в полном clinical evidence pipeline

Hybrid v7 является preprocessing/chunking слоем более крупной системы:

```text
scientific PDFs
      ↓
Hybrid PDF preprocessing
      ↓
traceable chunks
      ↓
clinical claim extraction
      ↓
quote / numeric / negation verification
      ↓
evidence cards
      ↓
deduplication / conflict detection
      ↓
recommendation draft
      ↓
expert editing
      ↓
export
```

Главное требование к этому проекту — не просто получить текст, а сохранить возможность ответить на вопрос:

> Из какого PDF, с какой страницы, из какого структурного блока и какого предложения появился конкретный downstream clinical claim?

Для этого в JSONL сохраняются `document_id`, `pages`, `source_block_ids`, `source_sentence_ids` и `section_path`.

---

## 36. Рекомендуемый рабочий сценарий

Для обычной работы:

```powershell
# 1. Активировать окружение
.\.venv\Scripts\Activate.ps1

# 2. Запустить GROBID
docker compose up -d

# 3. Проверить окружение
scipdf-chunks health --check-paddle

# 4. Полностью обработать PDF
scipdf-chunks prepare `
  .\data\input `
  -i .\data\intermediate `
  --paddle-mode all

# 5. Сформировать Hybrid chunks
scipdf-chunks chunk `
  .\data\intermediate `
  -o .\data\output

# 6. Проверить отчет
Get-Content .\data\output\run_report.json

# 7. Запустить regression checks, если в input есть диагностические статьи
python .\scripts\regression_check_two_articles.py `
  .\data\output `
  --strict
```

Если preprocessing уже выполнен корректно, на следующих итерациях достаточно повторять только шаг `chunk`.

---

## 37. Кратко

Hybrid v7 строится вокруг следующего принципа:

```text
Paddle   → визуальная структура
PyMuPDF  → точный native text + coordinates
GROBID   → научная структура
               ↓
           Page Fusion
               ↓
         structured.json
               ↓
structure-first chunking
+
semantic soft boundaries
               ↓
traceable evidence-sized chunks
```

Это позволяет сохранить структуру научной статьи, не разрезать клинические предложения посередине, учитывать смысловые переходы внутри разделов и получать чанки удобного размера для последующего извлечения доказательств.
