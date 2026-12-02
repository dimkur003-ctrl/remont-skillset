# Модель квартиры: контракт

Версия схемы: `remont/0.1`. Это единственный источник правды о квартире. Планы, проверки, 3D-вид, объёмы, смета и альбом выводятся из неё и вручную не правятся.

## Общие соглашения

- **Единицы.** Все длины и координаты — целые миллиметры. В диалоге с человеком агент говорит в сантиметрах или метрах.
- **Координаты.** Одна система на квартиру: `x` вправо, `y` вниз, начало в левом верхнем углу габарита. «Верх листа» — направление `−y`.
- **Стороны.** `N` — к `−y` (верх листа), `S` — к `+y`, `W` — к `−x`, `E` — к `+x`. Это стороны листа, не стороны света; реальный север задаёт `meta.north_deg`.
- **Идентификаторы.** Строки, уникальные в пределах модели, постоянные на всю жизнь объекта. Префиксы: `W` стена, `D` дверь или проём, `N` окно, `R` помещение, `X` неизменяемый объект, `F` предмет, `E` инженерная точка, `M` материал.
- **Геометрия первой версии.** Проверки и чертежи поддерживают только стены, параллельные осям. Схема косые стены допускает.
- **Происхождение.** Поле `basis` у объекта: `measured` (измерено), `document` (из документа), `told` (со слов), `assumed` (допущение), `unknown`.

## Файлы проекта пользователя

```
<проект>/
  project.json        состояние проекта: этап, активная модель
  apartment.json      план «как есть» (база)
  variants/<имя>.json вариант планировки: полная копия модели с изменениями
  brief.json          бриф для машин
  brief.md            бриф для человека
  journal.jsonl       журнал правок и решений, только дополнение
  estimate.json       смета
  out/                выпущенные листы и просмотрщики
```

`project.json`:

```json
{"schema": "remont-project/0.1", "name": "Квартира", "stage": "survey",
 "active_model": "apartment.json", "pack": "ru", "region": "ru-MOW"}
```

`stage` принимает значения: `survey`, `brief`, `layout`, `furnish`, `detail`, `render`, `estimate`, `album`.

## Корень модели

```json
{
  "meta": {}, "walls": [], "openings": [], "rooms": [], "fixed": [],
  "items": [], "points": [], "materials": [],
  "requirements": [], "decisions": [], "waivers": {}, "artifacts": []
}
```

Обязательны `meta`, `walls`, `rooms`. Остальные массивы могут отсутствовать; код читает их как пустые.

### meta

| Поле | Тип | Смысл |
|---|---|---|
| `schema` | строка | `remont/0.1` |
| `units` | строка | всегда `mm` |
| `name` | строка | название проекта |
| `country_pack`, `region`, `lang`, `currency` | строки | например `ru`, `ru-MOW`, `ru`, `RUB` |
| `revision` | целое | растёт на 1 при каждой правке через инструмент |
| `variant` | строка | имя варианта; у базы `as_is` |
| `north_deg` | число | угол от «верха листа» до севера по часовой стрелке |
| `ceiling_height` | целое | высота потолка по умолчанию |
| `building` | объект | см. ниже |

`meta.building`: `structure` (`panel_cross`, `panel_long`, `brick`, `monolith`, `frame`, `unknown`), `series` (строка), `floor` и `floors_total` (целые), `gas` (`true`/`false`), `stove` (`gas`, `electric`, `induction`, `unknown`), `below` (`same` — этажом ниже такая же квартира, `non_residential`, `unknown`), `slabs` (`concrete`, `wood`, `unknown`).

### walls

Стена — отрезок оси с толщиной.

| Поле | Смысл |
|---|---|
| `id` | идентификатор |
| `a`, `b` | концы оси `[x, y]` |
| `t` | толщина |
| `h` | высота; если нет — `meta.ceiling_height` |
| `layer` | `bearing` (несущая, неизменяема) или `partition` |
| `kind` | `facade`, `interapartment`, `inner` |
| `status` | `existing`, `demolish` (под снос), `new` |
| `material` | строка: `concrete`, `brick`, `gypsum_block`, `aerated`, `drywall`, `unknown` |
| `basis` | происхождение сведений о несущести и положении |

Стена со `status: demolish` остаётся в модели: она нужна листу демонтажа. Для всех остальных расчётов такой стены нет.

### openings

| Поле | Смысл |
|---|---|
| `id` | идентификатор |
| `wall` | идентификатор стены |
| `type` | `door`, `window`, `opening` (проём без полотна) |
| `offset` | расстояние от точки `a` стены до ближнего края проёма вдоль оси |
| `width` | ширина проёма |
| `sill`, `head` | низ и верх от пола |
| `hinge` | для двери: `start` — петли у края, ближнего к `a`; `end` — у дальнего |
| `opens_to` | для двери: идентификатор помещения, в которое открывается полотно; `out` — наружу из квартиры |
| `entrance` | `true` у входной двери |
| `status` | `existing`, `demolish`, `new` |

### rooms

| Поле | Смысл |
|---|---|
| `id`, `name` | идентификатор и название на языке проекта |
| `role` | `living`, `bedroom`, `kids`, `study`, `kitchen`, `kitchen_living`, `hall`, `corridor`, `bath`, `wc`, `bath_combined`, `laundry`, `storage`, `wardrobe`, `balcony`, `other` |
| `polygon` | чистый контур по внутренним граням стен, список `[x, y]` по часовой стрелке |
| `height` | высота; если нет — `meta.ceiling_height` |
| `finish` | `{"floor": "M1", "walls": "M2", "ceiling": "M3"}` — идентификаторы материалов |
| `doc_area_m2` | площадь по документу для сверки |
| `wet_original` | `true`, если по исходному плану помещение мокрое (санузел, ванная, кухня) |

Мокрые роли: `bath`, `wc`, `bath_combined`, `laundry`. Жилые роли: `living`, `bedroom`, `kids`, `study`, `kitchen_living`.

### fixed

Неизменяемые объекты: `id`, `kind` (`riser_drain`, `riser_water`, `vent`, `gas_inlet`, `radiator`, `panel` — электрощит, `column`), `at` `[x, y]`, необязательный `size` `[w, d]`, `room`, `basis`.

### items

Предметы: мебель, техника, сантехника.

| Поле | Смысл |
|---|---|
| `id`, `name` | идентификатор и название |
| `kind` | тип из словаря ниже |
| `room` | помещение |
| `rect` | `[x, y, w, d]` — прямоугольник в плане по осям в текущем положении: левый верхний угол, размер по `x`, размер по `y` |
| `front` | сторона листа, куда смотрит лицевая сторона: `N`, `E`, `S`, `W` |
| `z` | `[низ, верх]` от пола |
| `status` | `existing` (остаётся), `new`, `remove` |
| `keep` | `true` — вещь хозяев, обязана остаться |
| `product` | ссылка на товар в смете или `null` |
| `needs` | список подключений: `water`, `drain`, `socket`, `gas`, `vent` |

Словарь `kind`: `bed`, `crib`, `wardrobe`, `dresser`, `nightstand`, `sofa`, `armchair`, `coffee_table`, `tv`, `tv_stand`, `dining_table`, `chair`, `desk`, `office_chair`, `bookcase`, `shelf`, `kitchen_base` (нижние шкафы), `kitchen_wall` (верхние), `kitchen_island`, `fridge`, `stove`, `oven`, `sink_kitchen`, `dishwasher`, `washer`, `dryer`, `toilet`, `bidet`, `sink_bath`, `bathtub`, `shower`, `towel_rail`, `boiler`, `shoe_rack`, `coat_rack`, `bench`, `mirror`, `storage`, `other`.

### points

Инженерные точки.

| Поле | Смысл |
|---|---|
| `id`, `kind` | `socket`, `socket_power` (силовая), `switch`, `light_ceiling`, `light_wall`, `light_strip`, `water_cold`, `water_hot`, `drain`, `gas`, `vent_out`, `data`, `tv`, `ac_indoor`, `ac_outdoor`, `floor_heating_sensor`, `thermostat` |
| `room` | помещение |
| `at` | `[x, y]` |
| `z` | высота от чистого пола |
| `wall` | стена, на которой стоит точка, если она настенная |
| `state` | `existing`, `new`, `remove` |
| `circuit` | группа щита, строка |
| `controls` | для выключателя: список идентификаторов светильников |
| `count` | число постов в одной рамке или число ламп, по умолчанию 1 |
| `item` | предмет, который обслуживает точка |
| `note` | примечание на лист |

Зоны тёплого пола лежат в `rooms[].floor_heating`: `{"polygon": [...], "source": "electric" | "water_own" | "water_central"}`.

### materials

`id`, `kind` (`floor`, `wall`, `ceiling`, `baseboard`), `code` (метка на листе: «П1», «С2», «ПТ1»), `name`, `unit` (`m2`, `m`, `pcs`), `waste` (доля запаса, например `0.1`), `tile` (`{"w": 600, "h": 600, "joint": 2}` для плитки), `product`.

### requirements, decisions, waivers

- `requirements[]`: `{"id": "REQ-01", "text": "...", "priority": "must" | "want" | "never", "quote": "слова пользователя", "source": "brief", "status": "open" | "met" | "dropped", "met_by": "что это требование выполняет"}`.
- `decisions[]`: `{"id": "DEC-001", "date": "2026-11-12", "text": "...", "quote": "...", "refs": ["REQ-01", "F12"]}`. Только дополнение.
- `waivers`: `{"<id правила>:<id объекта>": "причина, со слов пользователя"}` — осознанно принятые отступления; проверка их не поднимает.

### artifacts

`{"id": "sheet-furniture", "path": "out/05-furniture.svg", "revision": 7, "status": "fresh" | "stale"}`. Любая правка модели через инструмент помечает все записи `stale`.

## Варианты

Вариант планировки — полная копия модели в `variants/<имя>.json` с `meta.variant` и `meta.base: "apartment.json"`. Несущие стены, фасад, стояки, вентканалы и окна в варианте совпадают с базой; инструмент проверки схемы это контролирует командой `validate --against apartment.json`.

## Инструмент

Все команды: `python3 <набор>/core/remont.py <команда>`. Список — `python3 core/remont.py --help`. Модель меняют только командой `edit`: она проверяет результат, увеличивает `meta.revision`, пишет строку в `journal.jsonl` и помечает листы устаревшими.

## Библиотека для кода

`core/remont/model.py` даёт загрузку и сохранение, поиск по идентификатору и геометрию: длину и направление стены, её внутренние грани, концы проёма, площадь и периметр многоугольника, принадлежность точки помещению, расстояние между прямоугольниками. Новый код использует эти функции и не пересчитывает геометрию по-своему.
