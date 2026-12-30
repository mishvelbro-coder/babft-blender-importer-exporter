# Ru version
# BABFT Universal Importer и Exporter для Blender

Импорт построек Build A Boat For Treasure в Blender, редактирование и экспорт обратно.

| Компонент | Версия | Файлы |
|---|---|---|
| Importer | 1.2.0 | `__init__.py`, `babft_materials.py`, `babft_pistons.py`, `blender_manifest.toml`, `materials/` |
| Exporter | 1.2.0 | `babft_export_v1_3_merged.py` |

## Установка

**Importer** (Blender 4.2+, как расширение):
1. Скачать zip
2. Установить как аддон `Edit > Preferences > Get Extensions > ▼ > Install from Disk...`
---

## Импорт

Запуск:

- `File > Import > BABFT Universal Importer`
- боковая панель 3D Viewport (`N`), вкладка **BABFT**
- перетаскивание файла в окно Blender

Расширения: `.build`, `.txt`, `.hgh`. Можно выбрать несколько файлов. Формат определяется по содержимому.

### Поддерживаемые форматы

| Формат | Признак |
|---|---|
| Compact | заголовок `#BlockTypes:` |
| BuilderHub BH2 | `BuilderHub_` или секция `[Build]` |
| LP (luau) | начинается с `LP_META`, данные после `LP_BUILD` |
| HGH v3 | JSON с `"h":"HGH"` |
| Named dict (delta) | `[names, {Тип: [блоки]}]` или `{Тип: [блоки]}` с `Position` и `Rotation` |
| Array | `[[тип, pos, look, up, size, ...], ...]` |
| Butter | JSON с `CFrame` |
| Legacy | текстовый (`/` и `:`) или старый JSON |

### Параметры

| Параметр | По умолчанию | Что делает |
|---|---|---|
| Лимит блоков | 90000 | максимум импортируемых блоков |
| Фильтр дубликатов | 6 | 6 = выключен, 1–5 = включён |
| Зазор между блоками | 0.0005 | уменьшает половину размера блока на это значение `(anti z fighting)` |
| Импорт невидимых | вкл | блоки с прозрачностью ≥ 0.95 идут в объект `_Invisible` |
| Использовать цвета | вкл | цвет пишется в атрибут `BABFT_Color` |
| Только механизмы | выкл | пропускает строительные блоки |
| Применять материалы | вкл | материалы по имени блока |
| Array: ID первого блока | 1 | нумерация в связях: 0 или 1 |
| Array: кто хранит связь | Источник | источник, получатель или обе стороны |
| Центровать постройку | выкл | сдвиг к началу координат, смещение запоминается |
| Отделять далёкие блоки | вкл | уносит их в скрытый объект `_Far` |
| Расстояние отделения | 2000 | порог после которого блоки дальше этого числа идут в Far |
| Задвинуть поршни | выкл | сдвигает подвижную часть поршней |

Блоки с мусорными координатами (не числа или по модулю больше 1e9) пропускаются.

### Задвигание поршней (beta, возможны баги)

Импортер ищет у каждого поршня основание и платформу, затем сдвигает меньшую сторону на `ExtendLength`. Цепочки поршней суммируются. Сдвинутые вершины попадают в вертекс-группу `PISTON_<n>_moving`, незадвинутые поршни выводятся в консоль (первые 10).

### Материалы

Материал и их привязки в папке `materials/<id>/`:

| Файл | Назначение |
|---|---|
| `albedo.png/jpg` | цвет (sRGB), альфа = маска подкраски цветом блока. Обязателен |
| `normal.png/jpg` | нормаль |
| `orm.png/jpg` | R = metallic, G = roughness |
| `material.json` | `{"label": "Бетон", "normal_strength": 2.0}` |

Свои материалы можно класть в `<папка пользователя Blender>/datafiles/babft_materials/`.

Соответствие «имя блока → материал» задаётся в `_blockmap.json`:

```json
{"rules": [["concrete", "concrete"], ["wood", "wood"]]}
```

Первый элемент ищется как подстрока в имени блока без учёта регистра. Срабатывает первое подходящее правило.

---

## Экспорт

1. Выделить меши.
2. `File > Export > BABFT Exporter`.

Скрытые объекты `_Far` добавляются к выделенным парным объектам автоматически.

**Один связный остров меша = один блок.** Не объединяйте вершины соседних блоков (Merge by Distance): они станут одним блоком.

### Форматы

| Формат | Описание |
|---|---|
| Array (Delta), по умолчанию | LookVector + UpVector |
| CFrame (Butter) | матрица поворота |
| Compact | компактная строка |
| Simple | тот же JSON, что Butter, но чуть полегче))) |

Array не сохраняет `CanCollide`, `CastShadow` и `Density`. Если они важны, используйте Butter или Compact.

### Параметры

| Параметр | По умолчанию | Что делает |
|---|---|---|
| Block Limit | 250000 | максимум блоков |
| Rounding Precision | 3 | знаков после запятой |
| Min Block Size | 0.01 | меньшие блоки пропускаются |
| Invert Y Axis | выкл | переворачивает позиции по высоте (повороты не меняются) |
| Import Gap | 0.0005 | возвращает зазор импорта. Должен совпадать с импортом |
| Restore Origin | вкл | возвращает исходные координаты |
| Color Mode | Local | цвета модели или один общий |
| Material Mode | Local | типы блоков из модели или один общий |
| Material Replace | выкл | замена одного типа на другой |
| Collision | Local | из метаданных, всегда вкл или выкл |
| Transparency Limit | 1.0 | более прозрачные блоки пропускаются |
| Cast Shadow | Local | из метаданных, всегда вкл или выкл |
| Logic | вкл | связи и значения механизмов |
| Butter Binds | Array | новый (массив) или старый (словарь) вид связей |
| Array Links | Source | кто хранит связь. Не проверено на реальном Array-файле |
| Array ID Base | 1 | ID первого блока |
| Compact: relative positions | вкл | позиции как разность с предыдущим блоком |

Меш без метаданных экспортируется как `PlasticBlock`.

---

## Данные, которые хранятся в меше

| Имя | Тип | Содержимое |
|---|---|---|
| `BABFT_Color` | цветовой атрибут | цвет блока |
| `BABFT_IslandMeta`, `_1`, ... | STRING на гранях | JSON блока |
| `BABFT_BlockType`, `_1`, ... | STRING на гранях | тип блока |
| `BABFT_Connections`, `_1`, ... | STRING на гранях | связи |
| `babft_origin_offset` | свойство объекта | смещение при центровке |

Длинные строки разбиты на куски по 250 байт.

Связи хранятся у **получателя** и перечисляют источники:

```
c2:<uid><bind>[:<key>],...
```

`bind`: `F`, `U`, `D`, `L`, `R` или `[ИмяБинда]`.

# Warning!
В разработке, Не все материалы babft поддерживаются, при экспорте возможна `потеря данных` при экспорте из некоторых форматов


# Eu version
# BABFT Universal Importer and Exporter for Blender

Import Build A Boat For Treasure builds into Blender, edit them and export them back.

| Component | Version | Files |
|---|---|---|
| Importer | 1.1.0 | `__init__.py`, `babft_materials.py`, `babft_pistons.py`, `blender_manifest.toml`, `materials/` |
| Exporter | 1.2.0 | `babft_export.py` |

## Installation

1. Download the zip.
2. Install it via `Edit > Preferences > Get Extensions > ▼ > Install from Disk...`

---

## Import

Ways to start:

- `File > Import > BABFT Universal Importer`
- 3D Viewport sidebar (`N`), **BABFT** tab
- drag and drop a file into the Blender window

Extensions: `.build`, `.txt`, `.hgh`. You can select several files at once. The format is detected from the content.

### Supported formats

| Format | Detected by |
|---|---|
| Compact | `#BlockTypes:` header |
| BuilderHub BH2 | `BuilderHub_` or a `[Build]` section |
| LP (luau) | starts with `LP_META`, data follows `LP_BUILD` |
| HGH v3 | JSON with `"h":"HGH"` |
| Named dict (Delta) | `[names, {Type: [blocks]}]`, or `{Type: [blocks]}` with `Position` and `Rotation` |
| Array | `[[type, pos, look, up, size, ...], ...]` |
| Butter | JSON with `CFrame` |
| Legacy | text (`/` and `:`) or old JSON |

### Options

The importer UI is in Russian, so the on-screen label is listed next to each option.

| Option | UI label | Default | Description |
|---|---|---|---|
| Block limit | Лимит блоков | 90000 | maximum number of imported blocks |
| Duplicate filter | Фильтр дубликатов | 6 | 6 = off, 1–5 = on |
| Block gap | Зазор между блоками | 0.0005 | shrinks each block's half-size by this value (anti z-fighting) |
| Import invisible | Импорт невидимых | on | blocks with transparency ≥ 0.95 go to the `_Invisible` object |
| Use colors | Использовать цвета | on | color is stored in the `BABFT_Color` attribute |
| Mechanisms only | Только механизмы | off | skips building blocks |
| Apply materials | Применять материалы | on | assigns materials by block name |
| Array: first block ID | Array: ID первого блока | 1 | link numbering starts at 0 or 1 |
| Array: link owner | Array: кто хранит связь | Source | source, receiver or both sides |
| Center build | Центровать постройку | off | moves the build to the origin and remembers the offset |
| Split far blocks | Отделять далёкие блоки | on | moves them to a hidden `_Far` object |
| Split distance | Расстояние отделения | 2000 | blocks farther than this go to `_Far` |
| Retract pistons | Задвинуть поршни | off | moves the moving part of each piston |

Blocks with broken coordinates (not a number, or absolute value above 1e9) are skipped.

### Piston retraction (beta, bugs are possible)

The importer finds the base and the platform of each piston, then moves the smaller side by `ExtendLength`. Offsets add up along piston chains. Moved vertices go to the `PISTON_<n>_moving` vertex group. Pistons that could not be retracted are printed to the console (first 10).

### Materials

Each material and its textures live in `materials/<id>/`:

| File | Purpose |
|---|---|
| `albedo.png/jpg` | color (sRGB), alpha = mask for tinting with the block color. Required |
| `normal.png/jpg` | normal map |
| `orm.png/jpg` | R = metallic, G = roughness |
| `material.json` | `{"label": "Concrete", "normal_strength": 2.0}` |

You can put your own materials in `<Blender user folder>/datafiles/babft_materials/`.

The "block name → material" mapping is set in `_blockmap.json`:

```json
{"rules": [["concrete", "concrete"], ["wood", "wood"]]}
```

The first item is matched as a case-insensitive substring of the block name. The first matching rule wins.

---

## Export

1. Select the meshes.
2. `File > Export > BABFT Exporter`.

Hidden `_Far` objects are added automatically when their paired object is selected.

**One connected mesh island = one block.** Do not merge vertices of neighboring blocks (Merge by Distance), or they become one block.

### Formats

| Format | Description |
|---|---|
| Array (Delta), default | LookVector + UpVector |
| CFrame (Butter) | rotation matrix |
| Compact | compact string |
| Simple | same JSON as Butter, just a tiny bit lighter ))) |

Array does not keep `CanCollide`, `CastShadow` or `Density`. If you need them, use Butter or Compact.

### Options

| Option | Default | Description |
|---|---|---|
| Block Limit | 250000 | maximum number of blocks |
| Rounding Precision | 3 | decimal places |
| Min Block Size | 0.01 | smaller blocks are skipped |
| Invert Y Axis | off | flips positions vertically (rotations are unchanged) |
| Import Gap | 0.0005 | adds the import gap back. Must match the import value |
| Restore Origin | on | restores the original coordinates |
| Color Mode | Local | model colors or one global color |
| Material Mode | Local | block types from the model or one global type |
| Material Replace | off | replaces one block type with another |
| Collision | Local | from metadata, always on or always off |
| Transparency Limit | 1.0 | more transparent blocks are skipped |
| Cast Shadow | Local | from metadata, always on or always off |
| Logic | on | links and mechanism values |
| Butter Binds | Array | new (array) or old (dictionary) link style |
| Array Links | Source | who stores the link. Not verified on a real Array file |
| Array ID Base | 1 | ID of the first block |
| Compact: relative positions | on | positions as a delta from the previous block |

A mesh without metadata is exported as `PlasticBlock`.

---

## Data stored in the mesh

| Name | Type | Content |
|---|---|---|
| `BABFT_Color` | color attribute | block color |
| `BABFT_IslandMeta`, `_1`, ... | face STRING | block JSON |
| `BABFT_BlockType`, `_1`, ... | face STRING | block type |
| `BABFT_Connections`, `_1`, ... | face STRING | links |
| `babft_origin_offset` | object property | centering offset |

Long strings are split into 250-byte chunks.

Links are stored on the **receiver** and list its sources:

```
c2:<uid><bind>[:<key>],...
```

`bind`: `F`, `U`, `D`, `L`, `R` or `[BindName]`.

# Warning!
Under development. Not all `babft` assets are supported; `data loss` may occur when exporting from certain formats.
