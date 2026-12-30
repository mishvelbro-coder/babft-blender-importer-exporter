bl_info = {
    "name": "BABFT Export v1.2 (face format v2)",
    "author": "mishvel",
    "version": (1, 2, 0),
    "blender": (4, 0, 0),
    "location": "File > Export",
    "category": "Import-Export"
}

import bpy, bmesh, os, json, re
import numpy as np
from bpy_extras.io_utils import ExportHelper

# =====================================================================
#  Общие помощники. ДОЛЖНЫ совпадать с импортёром (формат граней v2).
#  Связи в гранях хранятся у ПОЛУЧАТЕЛЯ и перечисляют его ИСТОЧНИКИ:
#      c2:<uid><bind>[:<key>],...      bind: F U D L R или [ИмяБинда]
#  Старый вид (v1 JSON {"block_id":..,"connections":[...]}) читается как
#  "владелец = получатель" (так устроен Butter).
# =====================================================================

CODE_BIND = {"F": "BindFire", "U": "BindUp", "D": "BindDown", "L": "BindLeft", "R": "BindRight"}
_RE_IN = re.compile(r"(\d+)(?:([FUDLR])|\[([^\]]+)\])(?::(-?\d+))?")


def decode_inputs(s):
    """строка связей грани -> [(src_uid, bind_name, key)]"""
    if not s:
        return []
    if s.startswith("{"):
        d = json.loads(s)
        return [(int(c["target"]), str(c["type"]), int(c.get("value", -1)))
                for c in d.get("connections", [])]
    if s.startswith("c2:"):
        s = s[3:]
    return [(int(m.group(1)), CODE_BIND.get(m.group(2)) or m.group(3),
             int(m.group(4)) if m.group(4) is not None else -1)
            for m in _RE_IN.finditer(s)]


def get_layers(mesh, base):
    """[base, base_1, base_2, ...] - слои-чанки одной строки (если есть)"""
    out, i = [], 0
    while True:
        name = base if i == 0 else f"{base}_{i}"
        a = mesh.attributes.get(name)
        if a is None:
            break
        out.append(a)
        i += 1
    return out


def read_chunked(layers, face_idx):
    """склеиваем байты чанков грани и только потом декодируем"""
    parts = []
    for layer in layers:
        v = layer.data[face_idx].value
        parts.append(v if isinstance(v, bytes) else str(v).encode("utf-8"))
    return b"".join(parts).decode("utf-8", errors="ignore").strip("\x00 \n\r\t")


def find_islands(bm):
    """острова граней (по общим вершинам). Порядок детерминированный:
    острова - по наименьшему индексу грани, грани внутри острова по возрастанию"""
    vert_faces = {}
    for f in bm.faces:
        for v in f.verts:
            vert_faces.setdefault(v.index, []).append(f.index)
    seen = bytearray(len(bm.faces))
    islands = []
    for start in range(len(bm.faces)):
        if seen[start]:
            continue
        seen[start] = 1
        stack, isl = [start], []
        while stack:
            c = stack.pop()
            isl.append(c)
            for v in bm.faces[c].verts:
                for n in vert_faces[v.index]:
                    if not seen[n]:
                        seen[n] = 1
                        stack.append(n)
        isl.sort()
        islands.append(isl)
    return islands


def read_island_meta(meta_layers, island):
    """первая грань острова с непустой метой -> (грань, dict)"""
    if meta_layers:
        for fi in island:
            s = read_chunked(meta_layers, fi)
            if s:
                try:
                    return fi, json.loads(s)
                except Exception:
                    pass
    return island[0], {}


def read_island_inputs(conn_layers, island):
    if conn_layers:
        for fi in island:
            s = read_chunked(conn_layers, fi)
            if s:
                try:
                    return decode_inputs(s)
                except Exception:
                    return []
    return []


# =====================================================================
#  Геометрия блока (numpy; без mathutils - легко тестировать)
# =====================================================================

P_POS = np.array(((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)))  # Blender -> Roblox
P_BL = P_POS.T                                                           # Roblox  -> Blender
DEFAULT_REF = P_BL                                                       # нулевой поворот Roblox в осях Blender


def geom_axes(normals):
    """3 ортогональные оси острова (столбцы) из нормалей граней; None если не вышло.
    Противоположные нормали (+Z и -Z) - это ОДНА ось, поэтому ищем ортогональную пару."""
    a0 = normals[0]
    a1 = next((n for n in normals if abs(float(a0 @ n)) < 0.02), None)
    if a1 is None:
        return None
    a2 = np.cross(a0, a1)
    a2 /= np.linalg.norm(a2)
    a1 = np.cross(a2, a0)
    return np.stack([a0, a1, a2], axis=1)


def snap_axes(G, ref):
    """для каждой оси ref берём ближайшую ± ось геометрии G (сохраняем исходную разметку X/Y/Z)"""
    d = ref.T @ G
    cols, used = [], set()
    for i in range(3):
        for j in np.argsort(-np.abs(d[i])):
            if int(j) not in used:
                used.add(int(j))
                cols.append((1.0 if d[i, j] >= 0 else -1.0) * G[:, j])
                break
    M = np.stack(cols, axis=1)
    if np.linalg.det(M) < 0:
        M[:, 2] *= -1.0
    return M


def island_frame(pts, normals, ref=None):
    """pts Nx3, normals Mx3 (мировые) , ref - оси из меты 'O' (столбцы, в осях Blender) или None.
    Возвращает (центр bbox в мире, M (столбцы - оси блока), размеры [sx,sy,sz], состояние)."""
    ref_use = DEFAULT_REF if ref is None else ref
    G = geom_axes(normals)
    state = "ref"
    if G is None:
        M, state = ref_use, "noaxes"
    else:
        M = snap_axes(G, ref_use)
        if ref is not None and all(np.linalg.norm(M[:, i] - ref[:, i]) < 1e-3 for i in range(3)):
            M = ref                      # блок не поворачивали - берём исходные числа как есть
        else:
            state = "snapped" if ref is not None else "geom"
    # центр считаем относительно середины самого блока: иначе ошибка оси (1e-4) умножается на координату
    # (для построек в тысячах/миллионах студов даёт смещение до десятков студов)
    c0 = pts.mean(axis=0)
    proj = (pts - c0) @ M
    mn, mx = proj.min(axis=0), proj.max(axis=0)
    return c0 + M @ ((mn + mx) / 2.0), M, mx - mn, state


# =====================================================================

def smart_round(value, precision):
    """Smart rounding with minimal size: removes trailing zeros"""
    rounded = round(value, precision)
    if abs(rounded - round(rounded)) < 10 ** -(precision + 1):
        return int(round(rounded))
    formatted = f"{rounded:.{precision}f}".rstrip('0').rstrip('.')
    return int(formatted) if '.' not in formatted else float(formatted)


def srgb_oetf(c):
    c = min(max(c, 0.0), 1.0)
    return c * 12.92 if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


B_TYPES = [
    ("PlasticBlock", "Plastic", ""), ("GlassBlock", "Glass", ""), ("MetalBlock", "Metal", ""),
    ("NeonBlock", "Neon", ""), ("ConcreteBlock", "Concrete", ""), ("WoodBlock", "Wood", ""),
    ("SmoothWoodBlock", "Smooth Wood", ""), ("LightBulb", "Light Bulb", ""), ("Delay", "Delay", ""),
    ("Note", "Note", ""), ("Seat", "Seat", ""), ("CoalBlock", "Coal", ""), ("GoldBlock", "Gold", ""),
    ("MarbleBlock", "Marble", ""), ("IceBlock", "Ice", ""), ("FabricBlock", "Fabric", ""),
    ("GrassBlock", "Grass", ""), ("Piston", "Piston", ""), ("Lamp", "Lamp", ""),
    ("ObsidianBlock", "Obsidian", ""), ("TitaniumBlock", "Titanium", ""), ("Sign", "Sign", ""),
    ("Switch", "Switch", ""), ("Portal", "Portal", ""), ("Candle", "Candle", ""),
    ("Throne", "Throne", ""), ("Motor", "Motor", ""), ("Hinge", "Hinge", ""), ("Wedge", "Wedge", "")
]


def cframe_to_look_up_vectors(cf9):
    """матрица CFrame (r00..r22 по строкам) -> LookVector, UpVector (numpy)"""
    r = np.array(cf9, dtype=float).reshape(3, 3)
    look = -r[:, 2]
    look = look / np.linalg.norm(look)
    up = r[:, 1]
    up = up - (up @ look) * look
    up = up / np.linalg.norm(up)
    right = np.cross(look, up)
    right /= np.linalg.norm(right)
    if float(np.cross(right, up) @ look) < 0.99:
        up = np.cross(right, look)
        up /= np.linalg.norm(up)
    return look, up


# ---------- запись связей в нужном формате ----------

def build_links(recs, mode):
    """recs: [{'gid', 'inputs':[(src_gid,bind,key)]}] -> {owner_gid: [[id,bind,key],...]}
    IN   - владелец = получатель, перечисляет источники (Butter)
    OUT  - владелец = источник, перечисляет цели (Delta/Helicopter)
    BOTH - обе стороны (LP)"""
    out = {}
    for r in recs:
        for s, b, k in r["inputs"]:
            if mode in ("IN", "BOTH"):
                out.setdefault(r["gid"], []).append([s, b, k])
            if mode in ("OUT", "BOTH"):
                out.setdefault(s, []).append([r["gid"], b, k])
    return out


def encode_state_code(anchored, cancollide, castshadow, transparency):
    """Кодирует состояние блока в один символ Base64.

    Порядок битов:
    - Anchored: False=0, True=1
    - CanCollide: False=0, True=1
    - CastShadow: False=0, True=1
    - Transparency: 0.0=0, 0.25=1, 0.5=2, 0.75=3, 1.0=4

    Индекс = Anchored*20 + CanCollide*10 + CastShadow*5 + TransparencyIndex
    """
    base64_chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

    # Округляем прозрачность до ближайшего значения
    transparency_values = [0.0, 0.25, 0.5, 0.75, 1.0]
    trans_idx = min(range(len(transparency_values)),
                    key=lambda i: abs(transparency_values[i] - transparency))

    index = (int(anchored) * 20 +
             int(cancollide) * 10 +
             int(castshadow) * 5 +
             trans_idx)

    return base64_chars[index] if 0 <= index < 40 else 'A'


def find_common_values(blocks_data, prec, min_count=3, pos_override=None):
    """Находит часто повторяющиеся значения - И целые массивы И отдельные компоненты.

    min_count=3 потому что:
    - Значение 2 байта: "10"
    - С маркером: "10a" (3 байта) + "a" (1 байт) = 4 байта на 2 использования
    - Экономия начинается с 3+ использований: "10a" + "a" + "a" = 5 байт вместо 6

    Returns:
        dict: {
            'world': {'full': {tuple: marker}, 'components': [{val: marker}, {}, {}]},
            'rotate': ...,
            'scale': ...
        }
    """
    from collections import Counter

    # Счётчики для полных массивов
    full_counters = {
        'world': Counter(),
        'rotate': Counter(),
        'scale': Counter()
    }

    # Счётчики для каждого компонента
    component_counters = {
        'world': [Counter(), Counter(), Counter()],
        'rotate': [Counter(), Counter(), Counter()],
        'scale': [Counter(), Counter(), Counter()]
    }

    for bi, block in enumerate(blocks_data):
        cf = block["data"]["CFrame"]

        # Позиция (в режиме DELTA - разности с предыдущим блоком)
        pos_tuple = pos_override[bi] if pos_override is not None else tuple(smart_round(cf[i], prec) for i in range(3))
        full_counters['world'][pos_tuple] += 1
        for i, val in enumerate(pos_tuple):
            component_counters['world'][i][val] += 1

        # Поворот
        rot_matrix = np.array(cf[3:12]).reshape(3, 3)
        sy = np.sqrt(rot_matrix[0, 0]**2 + rot_matrix[1, 0]**2)
        singular = sy < 1e-6

        if not singular:
            rx = np.arctan2(rot_matrix[2, 1], rot_matrix[2, 2])
            ry = np.arctan2(-rot_matrix[2, 0], sy)
            rz = np.arctan2(rot_matrix[1, 0], rot_matrix[0, 0])
        else:
            rx = np.arctan2(-rot_matrix[1, 2], rot_matrix[1, 1])
            ry = np.arctan2(-rot_matrix[2, 0], sy)
            rz = 0

        rot_tuple = tuple(smart_round(np.degrees(a), prec) for a in (rx, ry, rz))
        full_counters['rotate'][rot_tuple] += 1
        for i, val in enumerate(rot_tuple):
            component_counters['rotate'][i][val] += 1

        # Размер
        size_tuple = tuple(smart_round(block["data"]["Size"][i], prec) for i in range(3))
        full_counters['scale'][size_tuple] += 1
        for i, val in enumerate(size_tuple):
            component_counters['scale'][i][val] += 1

    # Присваиваем маркеры
    markers = {
        'world': {'full': {}, 'components': [{}, {}, {}]},
        'rotate': {'full': {}, 'components': [{}, {}, {}]},
        'scale': {'full': {}, 'components': [{}, {}, {}]}
    }

    available_markers = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'
    marker_idx = 0

    # Собираем все кандидаты (полные массивы + компоненты)
    candidates = []

    for field_name in ['world', 'rotate', 'scale']:
        # Полные массивы
        for value, count in full_counters[field_name].most_common():
            if count >= min_count:
                candidates.append((count, 'full', field_name, None, value))

        # Отдельные компоненты
        for comp_idx in range(3):
            for value, count in component_counters[field_name][comp_idx].most_common():
                if count >= min_count:
                    candidates.append((count, 'component', field_name, comp_idx, value))

    # Сортируем по частоте
    candidates.sort(reverse=True, key=lambda x: x[0])

    # Присваиваем маркеры
    for count, marker_type, field_name, comp_idx, value in candidates:
        if marker_idx >= len(available_markers):
            break

        marker = available_markers[marker_idx]
        if marker_type == 'full':
            markers[field_name]['full'][value] = marker
        else:
            markers[field_name]['components'][comp_idx][value] = marker

        marker_idx += 1

    return markers


def cn(v):
    """число -> строка без ведущего нуля: 0.01 -> .01, -0.5 -> -.5 (float() в Python/Lua их читает)"""
    s = str(v)
    if s.startswith("0."):
        return s[1:]
    if s.startswith("-0."):
        return "-" + s[2:]
    return s


_BIND_CODES = {"BindFire": "F", "BindUp": "U", "BindDown": "D", "BindLeft": "L", "BindRight": "R"}


def encode_binds(binds):
    """[[src_id, bind, key], ...] -> 'F23,45;U7:5;<Other>3'
    Буква = вход получателя, дальше ID источников; ':key' только если key != -1.
    Владелец связей - сам блок, поэтому его ID не пишется (ID = порядковый номер блока)."""
    ports = {}
    for bind in binds:
        if len(bind) < 2:
            continue
        key = bind[2] if len(bind) > 2 else -1
        src = str(bind[0]) if key == -1 else f"{bind[0]}:{key}"
        ports.setdefault(str(bind[1]), []).append(src)
    parts = []
    for name, sources in ports.items():
        code = _BIND_CODES.get(name)
        if code is None:
            if any(ch in name for ch in "_<>;\r\n"):
                raise ValueError(f"Недопустимое имя входа для Compact: {name!r}")
            code = f"<{name}>"
        parts.append(code + ",".join(sources))
    return ";".join(parts)


_STD_TRANSPARENCY = (0.0, 0.25, 0.5, 0.75, 1.0)


def split_transparency(t):
    """-> (значение для символа состояния, точное значение для '}' или None если стандартное)"""
    t = float(t)
    for s in _STD_TRANSPARENCY:
        if abs(t - s) < 0.0005:
            return s, None
    return 0.0, t


# знаки разметки compact: в тексте они пишутся как %XX
_ESC_CHARS = set("%_/\\[](){}@,:;<>=*!~#\r\n\t")


def esc(s):
    s = str(s)
    last = len(s) - 1
    return "".join("".join(f"%{b:02X}" for b in c.encode("utf-8"))
                   if c in _ESC_CHARS or (c == " " and i in (0, last)) else c
                   for i, c in enumerate(s))


def encode_mvalue(v, prec):
    """bool -> T/F, число -> число, список/словарь -> ~JSON, строка -> экранированная строка"""
    if isinstance(v, bool):
        return "T" if v else "F"
    if isinstance(v, (int, float)):
        return cn(smart_round(v, prec))
    if isinstance(v, (list, dict)):
        return "~" + esc(json.dumps(v, separators=(",", ":"), ensure_ascii=False))
    s = str(v)
    looks_typed = s in ("T", "F")
    try:
        float(s)
        looks_typed = True
    except ValueError:
        pass
    if looks_typed:     # строка "007" или "T" не должна стать числом/булевым
        return f"%{ord(s[0]):02X}" + esc(s[1:]) if ord(s[0]) < 128 else esc(s)
    return esc(s)


def build_mschema(blocks_data, name_to_id):
    """-> {id типа: (ключи, packed)}. Ключи - самый частый набор у типа; packed - все значения bool (пишутся 0/1 слитно)"""
    from collections import Counter
    sets = {}
    for b in blocks_data:
        mv = b["data"].get("MValues")
        if mv:
            sets.setdefault(name_to_id[b["mat"]], Counter())[tuple(mv)] += 1
    schema = {}
    for tid, c in sets.items():
        keys = c.most_common(1)[0][0]
        packed = all(isinstance(v, bool)
                     for b in blocks_data
                     if name_to_id[b["mat"]] == tid and tuple(b["data"].get("MValues") or ()) == keys
                     for v in b["data"]["MValues"].values())
        schema[tid] = (keys, packed)
    return schema


def export_compact_format(filepath, blocks_data, prec, delta=False):
    """Экспорт в компактный формат: _id/pos\rot[size](state){color}@custom]binds

    Формат блока:
    _TypeID/x,y,z\rx,ry,rz[sx,sy,sz](S){RRGGBB - без лишних закрывающих скобок

    Заголовок файла:
    #BlockTypes:Type0,Type1,Type2...
    #DefaultState:e (опционально - самое частое состояние)
    """
    from collections import Counter

    # Создаём таблицу типов блоков
    type_counter = Counter(block["mat"] for block in blocks_data)
    block_types = [name for name, _ in type_counter.most_common()]
    name_to_id = {name: idx for idx, name in enumerate(block_types)}

    # Находим самое частое состояние
    state_counter = Counter()
    for block in blocks_data:
        blk = block["data"]
        state_tuple = (
            blk.get("Anchored", True),
            blk.get("CanCollide", True),
            blk.get("CastShadow", True),
            split_transparency(blk.get("Transparency", 0.0))[0]
        )
        state_counter[state_tuple] += 1

    # Самое частое состояние = дефолт
    most_common_state, state_count = state_counter.most_common(1)[0]
    default_state = most_common_state
    default_state_code = encode_state_code(*default_state)

    print(f"[COMPACT] Дефолтное состояние (используется {state_count} раз): anchored={default_state[0]}, collision={default_state[1]}, shadow={default_state[2]}, transparency={default_state[3]} → код '{default_state_code}'")

    # === ОПТИМИЗАЦИЯ ЦВЕТОВ ===
    color_counter = Counter()
    for block in blocks_data:
        blk = block["data"]
        hex_color = blk.get("Color", "FFFFFF")
        color_counter[hex_color] += 1

    # Топ-3 цвета получают коды A, B, C
    top_colors = color_counter.most_common(3)
    default_color = top_colors[0][0] if top_colors else "FFFFFF"  # Самый частый = дефолт
    color_to_code = {}
    color_codes = ['A', 'B', 'C']

    # Первый цвет (самый частый) - дефолт, не пишем вообще
    # Следующие 2 получают коды
    for i in range(1, min(3, len(top_colors))):
        color_hex, count = top_colors[i]
        if count >= 10:  # Только если встречается часто
            color_to_code[color_hex] = color_codes[i]

    print(f"[COMPACT] Дефолтный цвет: {default_color} (используется {top_colors[0][1]} раз)")
    for color_hex, code in color_to_code.items():
        count = color_counter[color_hex]
        print(f"[COMPACT] Цвет {color_hex} → код '{code}' (используется {count} раз)")

    # Находим часто повторяющиеся значения (полные массивы + компоненты)
    # позиции: абсолютные или разности (Local-space относительно предыдущего блока)
    abs_pos = [tuple(smart_round(b["data"]["CFrame"][i], prec) for i in range(3)) for b in blocks_data]
    if delta:
        pos_list, prev = [], (0, 0, 0)
        for p_ in abs_pos:
            pos_list.append(tuple(smart_round(p_[k] - prev[k], prec) for k in range(3)))
            prev = p_
    else:
        pos_list = abs_pos
    markers = find_common_values(blocks_data, prec, pos_override=pos_list)

    mschema = build_mschema(blocks_data, name_to_id)
    output_lines = []
    used_markers = {
        'world': {'full': set(), 'components': [set(), set(), set()]},
        'rotate': {'full': set(), 'components': [set(), set(), set()]},
        'scale': {'full': set(), 'components': [set(), set(), set()]}
    }

    for bi, block in enumerate(blocks_data):
        mat = block["mat"]
        blk = block["data"]
        cf = blk["CFrame"]

        # === ПОЗИЦИЯ ===
        pos_values = pos_list[bi]

        # Проверяем маркер для полного массива
        full_marker = markers['world']['full'].get(pos_values)

        if full_marker and full_marker not in used_markers['world']['full']:
            # Первое использование полного массива
            pos_str = f"{cn(pos_values[0])},{cn(pos_values[1])},{cn(pos_values[2])}{full_marker}"
            used_markers['world']['full'].add(full_marker)
        elif full_marker and full_marker in used_markers['world']['full']:
            # Повторное использование - только маркер
            pos_str = full_marker
        else:
            # Покомпонентно
            pos_parts = []
            for i, val in enumerate(pos_values):
                comp_marker = markers['world']['components'][i].get(val)
                if comp_marker and comp_marker not in used_markers['world']['components'][i]:
                    pos_parts.append(f"{cn(val)}{comp_marker}")
                    used_markers['world']['components'][i].add(comp_marker)
                elif comp_marker and comp_marker in used_markers['world']['components'][i]:
                    pos_parts.append(comp_marker)
                else:
                    pos_parts.append(cn(val))
            pos_str = ",".join(pos_parts)

        # === ПОВОРОТ ===
        rot_matrix = np.array(cf[3:12]).reshape(3, 3)
        sy = np.sqrt(rot_matrix[0, 0]**2 + rot_matrix[1, 0]**2)
        singular = sy < 1e-6

        if not singular:
            rx = np.arctan2(rot_matrix[2, 1], rot_matrix[2, 2])
            ry = np.arctan2(-rot_matrix[2, 0], sy)
            rz = np.arctan2(rot_matrix[1, 0], rot_matrix[0, 0])
        else:
            rx = np.arctan2(-rot_matrix[1, 2], rot_matrix[1, 1])
            ry = np.arctan2(-rot_matrix[2, 0], sy)
            rz = 0

        rot_values = tuple(smart_round(np.degrees(a), prec) for a in (rx, ry, rz))

        # Пропускаем дефолтный поворот (0,0,0)
        is_default_rotation = all(abs(v) < 0.001 for v in rot_values)

        if is_default_rotation:
            rot_str = ""
        else:
            full_marker = markers['rotate']['full'].get(rot_values)
            if full_marker and full_marker not in used_markers['rotate']['full']:
                rot_str = f"{cn(rot_values[0])},{cn(rot_values[1])},{cn(rot_values[2])}{full_marker}"
                used_markers['rotate']['full'].add(full_marker)
            elif full_marker and full_marker in used_markers['rotate']['full']:
                rot_str = full_marker
            else:
                rot_parts = []
                for i, val in enumerate(rot_values):
                    comp_marker = markers['rotate']['components'][i].get(val)
                    if comp_marker and comp_marker not in used_markers['rotate']['components'][i]:
                        rot_parts.append(f"{cn(val)}{comp_marker}")
                        used_markers['rotate']['components'][i].add(comp_marker)
                    elif comp_marker and comp_marker in used_markers['rotate']['components'][i]:
                        rot_parts.append(comp_marker)
                    else:
                        rot_parts.append(cn(val))
                rot_str = ",".join(rot_parts)

        # === РАЗМЕР ===
        size_values = tuple(smart_round(blk['Size'][i], prec) for i in range(3))

        # Пропускаем дефолтный размер (2,2,2)
        is_default_size = all(abs(v - 2.0) < 0.01 for v in size_values)

        if is_default_size:
            size_str = ""
        else:
            full_marker = markers['scale']['full'].get(size_values)
            if full_marker and full_marker not in used_markers['scale']['full']:
                size_str = f"{cn(size_values[0])},{cn(size_values[1])},{cn(size_values[2])}{full_marker}"
                used_markers['scale']['full'].add(full_marker)
            elif full_marker and full_marker in used_markers['scale']['full']:
                size_str = full_marker
            else:
                size_parts = []
                for i, val in enumerate(size_values):
                    comp_marker = markers['scale']['components'][i].get(val)
                    if comp_marker and comp_marker not in used_markers['scale']['components'][i]:
                        size_parts.append(f"{cn(val)}{comp_marker}")
                        used_markers['scale']['components'][i].add(comp_marker)
                    elif comp_marker and comp_marker in used_markers['scale']['components'][i]:
                        size_parts.append(comp_marker)
                    else:
                        size_parts.append(cn(val))
                size_str = ",".join(size_parts)

        # ID типа блока вместо имени
        block_type_id = name_to_id[mat]

        # Код состояния - проверяем на дефолт
        is_anchored = blk.get("Anchored", True)
        is_cancollide = blk.get("CanCollide", True)
        is_castshadow = blk.get("CastShadow", True)
        transparency, exact_tr = split_transparency(blk.get("Transparency", 0.0))

        # Проверяем, совпадает ли с дефолтным состоянием
        current_state = (is_anchored, is_cancollide, is_castshadow, transparency)
        is_default_state = (current_state == default_state)

        if is_default_state:
            state_str = ""  # Вообще не пишем состояние
        else:
            state_code = encode_state_code(is_anchored, is_cancollide, is_castshadow, transparency)
            state_str = f"({state_code}"  # БЕЗ закрывающей скобки

        # Цвет - с кодами для популярных
        hex_color = blk.get("Color", "FFFFFF")

        # Проверяем на дефолтный цвет (вообще не пишем)
        if hex_color == default_color:
            color_str = ""
        # Проверяем на топ-цвет с кодом
        elif hex_color in color_to_code:
            color_str = f"{{{color_to_code[hex_color]}"
        else:
            color_str = f"{{{hex_color}"

        # Собираем базовую строку
        # Формат: TypeID/pos\rot[size + state (опционально) + color (опционально)
        # Пример: 0/10,20,30\\[  или  0/10,20,30\\[(B  или  0/10,20,30\\[(B{A
        parts = [str(block_type_id), "/", pos_str]

        if rot_str:  # Добавляем поворот если не дефолт
            parts.append("\\")
            parts.append(rot_str)

        if size_str:  # Добавляем размер если не дефолт
            parts.append("[")
            parts.append(size_str)

        if state_str:  # Добавляем состояние если не дефолт
            parts.append(state_str)

        if color_str:  # Добавляем цвет если не дефолт
            parts.append(color_str)

        # ')' - плотность, '}' - нестандартная прозрачность (после состояния и цвета)
        if blk.get("Density") is not None:
            parts.append(")" + cn(smart_round(float(blk["Density"]), max(prec, 3))))
        if exact_tr is not None:
            parts.append("}" + cn(smart_round(exact_tr, max(prec, 3))))

        block_str = "".join(parts)

        # MValues: по схеме типа - только значения; если набор ключей другой - '@!ключ:значение'
        mv = blk.get("MValues")
        if mv:
            keys, packed = mschema[block_type_id]
            if tuple(mv) == keys:
                if packed:
                    block_str += "@" + "".join("1" if mv[k] else "0" for k in keys)
                else:
                    block_str += "@" + ",".join(encode_mvalue(mv[k], prec) for k in keys)
            else:
                block_str += "@!" + ",".join(f"{esc(k)}:{encode_mvalue(v, prec)}" for k, v in mv.items())

        # Связи: ']F23,45;U7:5' - у получателя, по группе на каждый вход
        if blk.get("Binds"):
            binds_str = encode_binds(blk["Binds"])
            if binds_str:
                block_str += "]" + binds_str

        output_lines.append(block_str)

    # Записываем файл: заголовок с таблицей типов + дефолтное состояние + таблица цветов + блоки
    with open(filepath, "w", encoding="utf-8") as f:
        # Заголовок с таблицей типов блоков
        header = "#BlockTypes:" + ",".join(block_types)
        f.write(header + "\n")
        f.write("#Ver:2\n")
        if mschema:     # '*' = значения bool, пишутся слитно: @0100
            f.write("#MSchema:" + ";".join(
                f"{tid}={'*' if p else ''}" + ",".join(esc(k) for k in keys)
                for tid, (keys, p) in sorted(mschema.items())) + "\n")

        # Дефолтное состояние
        f.write(f"#DefaultState:{default_state_code}\n")
        if delta:
            f.write("#PosMode:D\n")      # позиции = разность с предыдущим блоком (первый - от 0,0,0)

        # Дефолтный цвет (самый частый - не пишется в блоках)
        f.write(f"#DefaultColor:{default_color}\n")

        # Таблица цветов (топ-2 и топ-3 с кодами A, B, C)
        if color_to_code:
            color_table = []
            # Восстанавливаем порядок: находим какой цвет имеет код A, B, C
            code_to_color = {v: k for k, v in color_to_code.items()}
            for code in ['A', 'B', 'C']:
                if code in code_to_color:
                    color_table.append(f"{code}={code_to_color[code]}")
            if color_table:
                f.write("#ColorCodes:" + ",".join(color_table) + "\n")

        # Блоки, разделённые символом _
        f.write("_".join(output_lines))

    return len(output_lines)


def export_array_format(filepath, blocks_data, prec):
    """[[type,[pos],[look],[up],[size],anchored,[r,g,b],[meta],[bindings]], ...]"""
    output_array = []
    for block in blocks_data:
        mat, blk = block["mat"], block["data"]
        cf = blk["CFrame"]
        pos = [smart_round(cf[0], prec), smart_round(cf[1], prec), smart_round(cf[2], prec)]
        look, up = cframe_to_look_up_vectors(cf[3:12])
        look_vec = [smart_round(float(x), prec) for x in look]
        up_vec = [smart_round(float(x), prec) for x in up]
        size = [smart_round(blk["Size"][i], prec) for i in range(3)]
        hex_color = blk.get("Color", "FFFFFF")
        color = [int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)]
        metadata_dict = {}
        if blk.get("Transparency", 0) > 0:
            metadata_dict["Transparency"] = blk["Transparency"]
        if blk.get("MValues"):
            metadata_dict.update(blk["MValues"])
        output_array.append([mat, pos, look_vec, up_vec, size, blk.get("Anchored", True),
                             color, [metadata_dict] if metadata_dict else [], blk.get("Binds", [])])
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(output_array, f, separators=(',', ':'))
    return len(output_array)


class EXPORT_OT_babft_ultimate(bpy.types.Operator, ExportHelper):
    bl_idname, bl_label, filename_ext = "export_scene.babft_ultimate", "BABFT - Export", ".build"
    filter_glob: bpy.props.StringProperty(default="*.build", options={'HIDDEN'})

    block_limit: bpy.props.IntProperty(
        name="1.1 Block Limit", description="Maximum number of blocks to export",
        default=250000, min=1, max=500000)
    round_precision: bpy.props.IntProperty(
        name="1.2 Rounding Precision", description="Decimal places for CFrame and sizes (3 removes micro-gaps)",
        default=3, min=0, max=6)
    min_block_size: bpy.props.FloatProperty(
        name="1.3 Min Block Size", description="Ignore blocks smaller than this size (studs)",
        default=0.01, min=0.0)
    invert_y_axis: bpy.props.BoolProperty(
        name="1.4 Invert Y Axis", description="Flip model vertically", default=False)
    gap_compensation: bpy.props.FloatProperty(
        name="1.5 Import Gap", description="Block gap used at import (size -= 2*gap there); added back to every size. 0 = off",
        default=0.0005, min=0.0, max=0.1, precision=5)
    restore_origin: bpy.props.BoolProperty(
        name="1.6 Restore Origin", description="Add back the offset saved by the importer (obj['babft_origin_offset']) so the build returns to its original coordinates",
        default=True)
    color_mode: bpy.props.EnumProperty(
        name="2.1 Color Mode", description="LOCAL uses model colors, GLOBAL paints entire model",
        items=[('LOCAL', "Local Face Colors", ""), ('GLOBAL', "Global Color", "")], default='LOCAL')
    global_color: bpy.props.FloatVectorProperty(
        name="Global Color", subtype='COLOR', description="Color to paint entire model (Global mode only)",
        default=(1.0, 1.0, 1.0), min=0.0, max=1.0)
    mat_mode: bpy.props.EnumProperty(
        name="2.2 Material Mode", description="LOCAL preserves materials, GLOBAL converts all to one material",
        items=[('LOCAL', "Local Island Materials", ""), ('GLOBAL', "Global Material", "")], default='LOCAL')
    global_material: bpy.props.EnumProperty(
        name="Material", items=B_TYPES, description="Material for entire model (Global mode only)",
        default="PlasticBlock")
    change_material: bpy.props.BoolProperty(
        name="2.3 Enable Material Replace", description="Replace one material type with another", default=False)
    find_material: bpy.props.EnumProperty(
        name="Find", items=B_TYPES, description="Material to find and replace", default="WoodBlock")
    replace_material: bpy.props.EnumProperty(
        name="Replace With", items=B_TYPES, description="Replacement material", default="MetalBlock")
    collision_mode: bpy.props.EnumProperty(
        name="3.1 Collision", description="LOCAL uses metadata, TRUE/FALSE forces collision on/off",
        items=[('LOCAL', "Local (From Metadata)", ""), ('TRUE', "Global (Always On)", ""),
               ('FALSE', "Global (Off)", "")], default='LOCAL')
    transparency_limit: bpy.props.FloatProperty(
        name="3.2 Transparency Limit", description="Skip blocks with transparency above this value",
        default=1.00, min=0.0, max=1.0)
    shadow_mode: bpy.props.EnumProperty(
        name="3.3 Cast Shadow", description="LOCAL uses metadata, TRUE/FALSE forces shadows on/off",
        items=[('LOCAL', "Local Shadows", ""), ('TRUE', "Enable All", ""), ('FALSE', "Disable All", "")],
        default='LOCAL')
    export_logic: bpy.props.BoolProperty(
        name="3.4 Logic (Binds/MValues)", description="Export mechanism logic (bindings and values)", default=True)
    file_format: bpy.props.EnumProperty(
        name="4.1 File Format",
        description="V1_FORMAT = Butter (CFrame), ARRAY_FORMAT = Delta (LookVector), COMPACT = Compact string format",
        items=[
            ('V1_FORMAT', "CFRAME (Butter)", "CFrame rotation matrix"),
            ('ARRAY_FORMAT', "Array Format (Delta)", "LookVector+UpVector format"),
            ('COMPACT', "Compact Format", "New compact string format: name/pos\\rot[size](state){color}"),
            ('SIMPLE', "Simple Version (No Meta)", "Lightweight version without metadata")
        ], default='ARRAY_FORMAT')
    compact_delta: bpy.props.BoolProperty(
        name="4.5 Compact: relative positions",
        description="COMPACT: write each position as a delta from the previous block (blocks are sorted spatially first). Smaller file",
        default=True)
    butter_binds: bpy.props.EnumProperty(
        name="4.2 Butter Binds",
        description="How Binds are written in Butter/Simple",
        items=[('ARRAY', "Array (smm2): [[id,type,key]]", "new Butter, owner lists its sources"),
               ('DICT_OLD', "Dict (old): {id:[{type,val}]}", "old Butter")], default='ARRAY')
    array_links: bpy.props.EnumProperty(
        name="4.3 Array Links",
        description="Who stores the link in Array format (UNVERIFIED - check on a real Array file)",
        items=[('OUT', "Source lists targets", "like the Delta named-dict (Helicopter)"),
               ('IN', "Receiver lists sources", "like Butter"),
               ('BOTH', "Both sides", "like LP")], default='OUT')
    array_id_base: bpy.props.IntProperty(
        name="4.4 Array ID Base", description="ID of the first block in Array format (0 or 1)",
        default=1, min=0, max=1)

    def draw(self, context):
        layout = self.layout
        b1 = layout.box(); b1.label(text="1. Geometry", icon='MESH_CUBE')
        b1.prop(self, "block_limit"); b1.prop(self, "round_precision"); b1.prop(self, "min_block_size")
        b1.prop(self, "invert_y_axis"); b1.prop(self, "gap_compensation"); b1.prop(self, "restore_origin")
        b2 = layout.box(); b2.label(text="2. Color and Materials", icon='MATERIAL'); b2.prop(self, "color_mode")
        if self.color_mode == 'GLOBAL': b2.prop(self, "global_color")
        b2.prop(self, "mat_mode")
        if self.mat_mode == 'GLOBAL': b2.prop(self, "global_material")
        b2.prop(self, "change_material")
        if self.change_material: b2.prop(self, "find_material"); b2.prop(self, "replace_material")
        b3 = layout.box(); b3.label(text="3. Block Data (Metadata)", icon='TRACKING')
        b3.prop(self, "collision_mode"); b3.prop(self, "transparency_limit"); b3.prop(self, "shadow_mode")
        b3.prop(self, "export_logic")
        b4 = layout.box(); b4.label(text="4. File Format", icon='FILE_TEXT'); b4.prop(self, "file_format")
        if self.file_format == 'ARRAY_FORMAT':
            b4.prop(self, "array_links"); b4.prop(self, "array_id_base")
        else:
            b4.prop(self, "butter_binds")
        if self.file_format == 'COMPACT':
            b4.prop(self, "compact_delta")

    def execute(self, context):
        selected_meshes = [o for o in context.selected_objects if o.type == 'MESH']
        # скрытые *_Far (дальние блоки импортёра) выделить нельзя -> добавляем их к выбранным парам автоматически
        # ключ постройки: имя без _Far / _Invisible (суффикс .001 сохраняется)
        def build_key(name):
            return re.sub(r"(_Far)?(_Invisible)?(?=(\.\d{3})?$)", "", name, count=1)
        _have = {o.name for o in selected_meshes}
        _keys = {build_key(n) for n in _have}
        for o in context.view_layer.objects:
            if o.type == 'MESH' and o.name not in _have and "_Far" in o.name and o.hide_get() and build_key(o.name) in _keys:
                selected_meshes.append(o)
        selected_meshes.sort(key=lambda o: o.name)
        if not selected_meshes:
            self.report({'ERROR'}, "Select mesh objects")
            return {'CANCELLED'}

        prec = self.round_precision
        gap2 = 2.0 * self.gap_compensation
        g_hex = "".join(f"{int(self.global_color[i] * 255):02x}" for i in range(3)).upper()
        recs, seen_uid = [], set()
        stat = {"dup_uid": 0, "snapped": 0, "noaxes": 0}

        # ---------- проход 1: острова -> записи блоков ----------
        for obj in selected_meshes:
            mesh = obj.data
            bm = bmesh.new()
            bm.from_mesh(mesh)
            bm.faces.ensure_lookup_table()
            bm.verts.ensure_lookup_table()

            meta_layers = get_layers(mesh, "BABFT_IslandMeta")
            conn_layers = get_layers(mesh, "BABFT_Connections")
            color_layer = mesh.color_attributes.get("BABFT_Color")
            mw = np.array(obj.matrix_world)
            mw3, mt = mw[:3, :3], mw[:3, 3]
            origin = np.zeros(3)
            if self.restore_origin:
                try:
                    origin = np.array([float(x) for x in obj.get("babft_origin_offset", (0, 0, 0))][:3])
                    if origin.shape != (3,):
                        origin = np.zeros(3)
                except Exception:
                    origin = np.zeros(3)

            for island in find_islands(bm):
                if len(recs) >= self.block_limit:
                    break
                face0, meta = read_island_meta(meta_layers, island)

                uid = meta.get("I")
                primary = isinstance(uid, int) and uid not in seen_uid
                if isinstance(uid, int):
                    if primary:
                        seen_uid.add(uid)
                    else:
                        stat["dup_uid"] += 1      # копия после Shift+D: получит новый ID, ссылок на неё нет

                transparency_val = float(meta.get("T", 0.0))
                if transparency_val > self.transparency_limit:
                    continue

                mat = meta.get("N", "PlasticBlock")
                if self.mat_mode == 'GLOBAL':
                    mat = self.global_material
                if self.change_material and mat == self.find_material:
                    mat = self.replace_material

                vidx = sorted({v.index for fi in island for v in bm.faces[fi].verts})
                pts = np.array([tuple(bm.verts[i].co) for i in vidx]) @ mw3.T + mt
                nrm = np.array([tuple(bm.faces[fi].normal) for fi in island]) @ mw3.T
                nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)

                ref = None
                if "O" in meta:
                    try:
                        o = [float(x) for x in meta["O"].split(":")]
                        if len(o) == 12:
                            ref = P_BL @ np.array(o[3:12]).reshape(3, 3)   # столбцы = оси Roblox в осях Blender
                    except Exception:
                        pass

                center, M, size, state = island_frame(pts, nrm, ref)
                if state in stat:
                    stat[state] += 1
                if state == "snapped":
                    stat["snapped"] += 1
                size = size + gap2
                if (size < self.min_block_size).any():
                    continue

                pos = P_POS @ center
                if self.invert_y_axis:
                    pos[1] = -pos[1]
                pos = pos + origin          # исходные координаты постройки (Roblox)
                R = P_POS @ M

                hex_c = g_hex if self.color_mode == 'GLOBAL' else "FFFFFF"
                if self.color_mode == 'LOCAL' and color_layer:
                    li = mesh.polygons[face0].loop_indices[0]
                    c = color_layer.data[li].color
                    hex_c = "".join(f"{int(round(srgb_oetf(c[i]) * 255)):02x}" for i in range(3)).upper()

                inputs = read_island_inputs(conn_layers, island) if self.export_logic else []
                recs.append({
                    "uid": uid if primary else None, "meta": meta, "mat": mat, "T": transparency_val,
                    "pos": pos, "R": R, "size": size, "hex": hex_c, "inputs_uid": inputs})
            bm.free()

        if not recs:
            self.report({'ERROR'}, "No blocks to export (check size / transparency filters)")
            return {'CANCELLED'}

        if self.file_format == 'COMPACT' and self.compact_delta:
            # соседи рядом -> маленькие разности. ID выдаются после сортировки, связи остаются верными
            recs.sort(key=lambda r: (round(float(r["pos"][0]) / 8), round(float(r["pos"][1]) / 8),
                                     round(float(r["pos"][2]) / 8), float(r["pos"][0]), float(r["pos"][1]), float(r["pos"][2])))

        # ---------- проход 2: ID и связи ----------
        base = self.array_id_base if self.file_format == 'ARRAY_FORMAT' else 1
        uid_to_gid = {}
        for i, r in enumerate(recs):
            r["gid"] = base + i
            if r["uid"] is not None:
                uid_to_gid[r["uid"]] = r["gid"]
        dangling = 0
        for r in recs:
            r["inputs"] = []
            for s, b, k in r["inputs_uid"]:
                if s in uid_to_gid:
                    r["inputs"].append((uid_to_gid[s], b, k))
                else:
                    dangling += 1

        if self.file_format == 'ARRAY_FORMAT':
            links = build_links(recs, self.array_links)
        else:
            links = build_links(recs, "IN")

        # ---------- сборка блоков ----------
        output_data, blocks_list = {}, []
        for r in recs:
            meta = r["meta"]
            cf_arr = [smart_round(float(x), prec) for x in r["pos"]] + \
                     [smart_round(float(x), prec) for x in r["R"].reshape(9)]
            blk = {
                "ID": r["gid"],
                "Transparency": r["T"],
                "Anchored": meta.get("A", True),
                "CanCollide": meta.get("C", True) if self.collision_mode == 'LOCAL' else (self.collision_mode == 'TRUE'),
                "Color": r["hex"],
                "CFrame": cf_arr,
                "CastShadow": meta.get("S", True) if self.shadow_mode == 'LOCAL' else (self.shadow_mode == 'TRUE'),
                "Size": [smart_round(float(x), prec) for x in r["size"]]
            }
            if "D" in meta:
                blk["Density"] = meta["D"]
            if self.export_logic and "M" in meta:
                blk["MValues"] = meta["M"]
            lst = links.get(r["gid"])
            if self.export_logic and lst:
                if self.file_format != 'ARRAY_FORMAT' and self.butter_binds == 'DICT_OLD':
                    d = {}
                    for t, b, k in lst:
                        d.setdefault(str(t), []).append({"type": b, "val": k})
                    blk["Binds"] = d
                else:
                    blk["Binds"] = lst
            blocks_list.append({"mat": r["mat"], "data": blk})
            output_data.setdefault(r["mat"], []).append(blk)

        try:
            if self.file_format == 'ARRAY_FORMAT':
                n = export_array_format(self.filepath, blocks_list, prec)
            elif self.file_format == 'COMPACT':
                n = export_compact_format(self.filepath, blocks_list, prec, delta=self.compact_delta)
            else:
                final_json = {"Data": output_data}
                if self.file_format == 'V1_FORMAT':
                    final_json["AutoBuild_Version"] = "v1"
                with open(self.filepath, "w", encoding="utf-8") as f:
                    json.dump(final_json, f, separators=(',', ':'))
                n = len(recs)
            msg = f"{self.file_format} export complete! Blocks: {n}"
            if dangling: msg += f" | links to missing blocks dropped: {dangling}"
            if stat["dup_uid"]: msg += f" | duplicated uids renumbered: {stat['dup_uid']}"
            if stat["snapped"]: msg += f" | rotated blocks re-oriented: {stat['snapped']}"
            if stat["noaxes"]: msg += f" | blocks without axes (kept O): {stat['noaxes']}"
            self.report({'INFO'}, msg)
        except Exception as e:
            self.report({'ERROR'}, f"Error: {str(e)}")
            return {'CANCELLED'}
        return {'FINISHED'}


def menu_layout_core_func(self, context):
    self.layout.operator(EXPORT_OT_babft_ultimate.bl_idname, text="BABFT Exporter 1.1 (.build)")


def register():
    bpy.utils.register_class(EXPORT_OT_babft_ultimate)
    bpy.types.TOPBAR_MT_file_export.append(menu_layout_core_func)


def unregister():
    bpy.utils.unregister_class(EXPORT_OT_babft_ultimate)
    bpy.types.TOPBAR_MT_file_export.remove(menu_layout_core_func)


if __name__ == "__main__":
    register()