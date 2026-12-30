bl_info = {
    "name": "BABFT Universal Importer v1.2",
    "author": "mishvel",
    "version": (1, 2, 0),
    "blender": (4, 0, 0),
    "location": "File > Import > BABFT Universal Importer",
    "description": "Объединенный импортер с поддержкой множества форматов",
    "category": "Import-Export",
}

import bpy
import os
import re
import math
import json
from mathutils import Vector, Matrix, Quaternion
from bpy_extras.io_utils import ImportHelper

try:
    from . import babft_materials
except ImportError:
    babft_materials = None
try:
    from . import babft_pistons
except ImportError:
    babft_pistons = None
try:
    from . import babft_export
except ImportError:
    babft_export = None

def register():
    for c in _classes:
        bpy.utils.register_class(c)
    bpy.types.TOPBAR_MT_file_import.append(menu_layout_func)
    if babft_export is not None:
        babft_export.register()

def unregister():
    if babft_export is not None:
        babft_export.unregister()
    bpy.types.TOPBAR_MT_file_import.remove(menu_layout_func)
    for c in reversed(_classes):
        bpy.utils.unregister_class(c)

_OPTS = {"materials": True, "split_far": True, "far_distance": 2000.0, "center": False}
_STATS = {"skipped": 0, "far": 0}
_MAX_COORD = 1.0e9
_RE_NAME = re.compile(r'"N":"([^"]*)"')

def _apply_block_materials(obj, meta_store):
    if babft_materials is None or not _OPTS.get("materials"):
        return
    try:
        ids = []
        for s in meta_store:
            m = _RE_NAME.search(s)
            ids.append(babft_materials.material_for_block(m.group(1)) if m else None)
        if any(ids):
            babft_materials.assign_materials(obj, ids)
    except Exception as e:
        print(f"[BABFT] Материалы не назначены: {e}")

def _viewport_material(context):
    screen = getattr(context, "screen", None)
    if not screen:
        return
    for area in screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.shading.type = 'MATERIAL'

CODE_BIND = {"F": "BindFire", "U": "BindUp", "D": "BindDown", "L": "BindLeft", "R": "BindRight"}
BIND_CODE = {v: k for k, v in CODE_BIND.items()}
_RE_INPUTS = re.compile(r"(\d+)(?:([FUDLR])|\[([^\]]+)\])(?::(-?\d+))?")
_PREFIX = "c2:"

def decode_inputs(s):
    if not s:
        return []

    if s.startswith("{"):
        try:
            d = json.loads(s)
            return [(int(c["target"]), str(c["type"]), int(c.get("value", -1)))
                    for c in d.get("connections", [])]
        except Exception:
            return []

    if s.startswith(_PREFIX):
        s = s[len(_PREFIX):]

    out = []
    for m in _RE_INPUTS.finditer(s):
        uid = int(m.group(1))
        bind_name = CODE_BIND.get(m.group(2)) or m.group(3)
        key = int(m.group(4)) if m.group(4) is not None else -1
        out.append((uid, bind_name, key))
    return out

def encode_inputs(entries):
    parts = []
    for src, bind, key in entries:
        bind = str(bind).strip() if bind is not None else ""
        if not bind:
            continue
        try:
            key = int(key) if not isinstance(key, bool) and key is not None else -1
        except (TypeError, ValueError):
            key = -1
        code = BIND_CODE.get(bind) or f"[{bind.replace(']', '').replace(',', '')}]"
        parts.append(f"{src}{code}" + (f":{key}" if key != -1 else ""))
    return _PREFIX + ",".join(parts) if parts else ""

def _s2l(c):
    c = min(max(c, 0.0), 1.0)
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

def hex_to_rgb_linear(hex_str):
    if not hex_str:
        return (0.214, 0.214, 0.214, 1.0)
    hex_str = hex_str.strip('#"')
    if len(hex_str) != 6:
        return (0.214, 0.214, 0.214, 1.0)
    try:
        r = int(hex_str[0:2], 16) / 255.0
        g = int(hex_str[2:4], 16) / 255.0
        b = int(hex_str[4:6], 16) / 255.0
        return (_s2l(r), _s2l(g), _s2l(b), 1.0)
    except ValueError:
        return (0.214, 0.214, 0.214, 1.0)

def extract_blocks(raw):
    return re.findall(r'\{[^{}]*\}', raw or "")

def get_field(block, name):
    pattern_string = '"' + str(name) + '"\\s*:\\s*"([^"]+)"'
    m = re.search(pattern_string, block)
    if m: return m.group(1)

    pattern_number = '"' + str(name) + '"\\s*:\\s*([^,\\s\\}\\]]+)'
    m = re.search(pattern_number, block)
    if m: return m.group(1)
    return None

def parse_vec_safe(s):
    if not s:
        return Vector((0.0, 0.0, 0.0))
    if isinstance(s, list):
        if len(s) > 3:
            print(f"[WARNING] parse_vec_safe получил список длины {len(s)}: {s[:10]}")
        nums = [float(x) for x in s[:3]]
    else:
        nums = [float(n) for n in re.findall(r'-?\d+\.?\d*(?:[eE][+-]?\d+)?', s)]
    while len(nums) < 3:
        nums.append(0.0)
    return Vector((nums[0], nums[1], nums[2]))

def parse_color_fast(s, use_color):
    """sRGB -> Linear"""
    if not use_color or not s:
        return (0.214, 0.214, 0.214, 1.0)
    if isinstance(s, list):
        nums = [float(x) for x in s[:3]]
    else:
        nums = [float(n) for n in re.findall(r'\d+\.?\d*', s)]

    while len(nums) < 3:
        nums.append(153.0)

    if any(n > 1.0 for n in nums[:3]):
        return (_s2l(nums[0] / 255.0), _s2l(nums[1] / 255.0), _s2l(nums[2] / 255.0), 1.0)
    return (_s2l(nums[0]), _s2l(nums[1]), _s2l(nums[2]), 1.0)

_CHUNK = 250

def _set_chunked(mesh, base, values, chunk=_CHUNK):
    enc = [(v.encode('utf-8') if v else b'') for v in values]
    n_faces = len(mesh.polygons)
    layers = max(((len(b) + chunk - 1) // chunk for b in enc), default=0)
    for ci in range(layers):
        layer = mesh.attributes.new(name=base if ci == 0 else f"{base}_{ci}", type='STRING', domain='FACE')
        for fi, b in enumerate(enc[:n_faces]):
            part = b[ci * chunk:(ci + 1) * chunk]
            if part:
                layer.data[fi].value = part

def build_mesh_obj(filepath, mesh_vertices, mesh_faces, block_colors_store, use_color, block_meta_store, block_connections_store=None, suffix=""):
    if not mesh_vertices: return None

    file_base_name = os.path.splitext(os.path.basename(filepath))[0] + suffix
    mesh_data = bpy.data.meshes.new(name=file_base_name + "_Mesh")
    mesh_data.from_pydata(mesh_vertices, [], mesh_faces)
    mesh_data.update()

    if use_color and block_colors_store:
        color_layer = mesh_data.color_attributes.new(name="BABFT_Color", type='BYTE_COLOR', domain='CORNER')
        corner_colors = []
        for f_idx, poly in enumerate(mesh_data.polygons):
            poly.use_smooth = False
            color = block_colors_store[f_idx]
            for _ in range(len(poly.loop_indices)):
                corner_colors.extend(color)
        color_layer.data.foreach_set("color", corner_colors)
        mesh_data.update()
    else:
        for poly in mesh_data.polygons:
            poly.use_smooth = False
        mesh_data.update()

    if block_meta_store:
        _set_chunked(mesh_data, "BABFT_IslandMeta", block_meta_store)
        names = []
        for m_ in block_meta_store:
            r_ = _RE_NAME.search(m_)
            names.append(r_.group(1) if r_ else "")
        _set_chunked(mesh_data, "BABFT_BlockType", names)
    if block_connections_store:
        _set_chunked(mesh_data, "BABFT_Connections", block_connections_store)
    mesh_data.update()

    root_obj = bpy.data.objects.new(file_base_name, mesh_data)
    bpy.context.collection.objects.link(root_obj)
    if block_meta_store:
        _apply_block_materials(root_obj, block_meta_store)

    print(f"Создан объект: {file_base_name} с {len(mesh_vertices)} вершинами")
    return root_obj

def _resolve_inputs(blocks, mode):
    out, seen = {}, set()
    for uid, (vals, ents) in blocks.items():
        for other, bind, key in ents:
            ovals = blocks.get(other, ({}, None))[0]
            mine = key != -1 and vals.get(bind) == key
            theirs = key != -1 and ovals.get(bind) == key
            if mine and not theirs:
                recv, src = uid, other
            elif theirs and not mine:
                recv, src = other, uid
            elif mode == "IN":
                recv, src = uid, other
            elif mode == "OUT":
                recv, src = other, uid
            else:
                recv, src = (uid, other) if uid <= other else (other, uid)
            k = (recv, src, bind, key)
            if k not in seen:
                seen.add(k)
                out.setdefault(recv, []).append((src, bind, key))
    return out

def _inst_bind_entries(inst):
    ents = []
    try:
        bind_table = inst.get("BindTable")
        if isinstance(bind_table, list):
            for bind in bind_table:
                if isinstance(bind, list) and len(bind) >= 2:
                    ents.append((int(bind[0]), str(bind[1]), int(bind[2]) if len(bind) > 2 else -1))
                elif isinstance(bind, dict) and "value" in bind:
                    va = bind["value"]
                    if isinstance(va, list) and len(va) >= 2:
                        ents.append((int(va[0]), str(va[1]), int(va[2]) if len(va) > 2 else -1))
        binds = inst.get("Binds")
        if isinstance(binds, dict):
            for target_id, bind_list in binds.items():
                if isinstance(bind_list, list):
                    for bi in bind_list:
                        if isinstance(bi, dict):
                            ents.append((int(target_id), bi.get("type", ""), bi.get("val", -1)))
        bindings = inst.get("Bindings")
        if isinstance(bindings, list):
            for bind in bindings:
                if isinstance(bind, dict):
                    ents.append((bind.get("target", 0), bind.get("name", ""), bind.get("value", -1)))
    except (TypeError, ValueError):
        pass
    return ents

def _array_inputs(parsed, base, mode):
    blocks = {}
    for idx, item in enumerate(parsed):
        if not isinstance(item, list) or len(item) < 5:
            continue
        vals = {}
        if len(item) > 7 and isinstance(item[7], list) and item[7] and isinstance(item[7][0], dict):
            vals = item[7][0]
        ents = []
        last = item[-1]
        if len(item) - 1 >= 8 and isinstance(last, list):
            for bind in last:
                if isinstance(bind, list) and len(bind) >= 2:
                    try:
                        ents.append((int(bind[0]), str(bind[1]), int(bind[2]) if len(bind) > 2 else -1))
                    except (TypeError, ValueError):
                        pass
        blocks[idx + base] = (vals, ents)
    return _resolve_inputs(blocks, mode)

def _meta_o(pos, mat_rot):
    nums = [pos[0], pos[1], pos[2]] + [mat_rot[r][c] for r in range(3) for c in range(3)]
    return ":".join(f"{float(n):.6f}".rstrip('0').rstrip('.') for n in nums)

def _median_center(positions):
    import statistics
    if not positions or not _OPTS.get("center", False):
        return (0.0, 0.0, 0.0)
    return tuple(float(round(statistics.median(p[k] for p in positions))) for k in range(3))

def _good_pos(p):
    return p is not None and len(p) >= 3 and all(math.isfinite(c) and abs(c) <= _MAX_COORD for c in p[:3])

def _tag_origin(obj, center):
    if obj is not None:
        obj["babft_origin_offset"] = [float(center[0]), float(center[1]), float(center[2])]
    return obj

def _far_set(entries):
    import statistics
    if not entries or not _OPTS.get("split_far", True):
        return set()
    med = [statistics.median(p[k] for _, p in entries) for k in range(3)]
    limit = _OPTS.get("far_distance", 2000.0)
    return {key for key, p in entries if max(abs(p[k] - med[k]) for k in range(3)) > limit}

def _array_groups(parsed):
    entries = []
    for idx, it in enumerate(parsed):
        if isinstance(it, list) and len(it) >= 5 and isinstance(it[1], list):
            try:
                pp = [float(x) for x in it[1][:3]]
            except (TypeError, ValueError):
                continue
            if _good_pos(pp):
                entries.append((idx, pp))
    far = _far_set(entries)
    if not far:
        return [("", False, None)]
    near = {idx for idx, _ in entries} - far
    _STATS["far"] += len(far)
    return [("", False, near), ("_Far", True, far)]


def import_array_format(filepath, block_limit, use_color, block_gap, import_invisible, only_mechanisms, only_idx=None):
    with open(filepath, "r", encoding="utf-8-sig", errors="ignore") as f:
        raw_content = f.read().strip()

    if not raw_content:
        print("[BABFT] Файл пуст")
        return None, None

    try:
        parsed = json.loads(raw_content)
    except Exception as e:
        print(f"[BABFT] Ошибка парсинга массива: {e}")
        return None, None

    mesh_vertices, mesh_faces, block_colors_store, block_meta_store = [], [], [], []
    inv_vertices, inv_faces, inv_colors_store, inv_meta_store = [], [], [], []
    block_connections_store, inv_connections_store = [], []
    actual_blocks, actual_inv = 0, 0

    building_keywords = ["Block", "Plate", "Truss", "Brick", "Pole", "Beam", "Wall"]

    P = Matrix(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, -1.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
    P_inv = P.inverted()

    cube_verts = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1), (-1,-1,1), (1,-1,1), (1,1,1), (-1,1,1)]
    cube_faces = [(0,1,2,3), (4,5,6,7), (0,1,5,4), (2,3,7,6), (1,2,6,5), (0,3,7,4)]
    wedge_verts = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1), (-1,-1,1), (1,-1,1)]
    wedge_faces = [(0,1,2,3), (0,1,5,4), (2,3,4,5), (0,3,4), (1,2,5)]

    positions = []
    for _k, it in enumerate(parsed):
        if only_idx is not None and _k not in only_idx:
            continue
        if isinstance(it, list) and len(it) >= 5 and isinstance(it[1], list):
            try:
                pp = [float(x) for x in it[1][:3]]
            except (TypeError, ValueError):
                continue
            if _good_pos(pp):
                positions.append(pp)
    center = _median_center(positions)
    _STATS["center"] = center
    array_base = _OPTS.get("array_id_base", 1)
    array_inputs = _array_inputs(parsed, array_base, _OPTS.get("array_links", "OUT"))

    for item_idx, item in enumerate(parsed):
        if only_idx is not None and item_idx not in only_idx:
            continue
        if not isinstance(item, list) or len(item) < 5 or (actual_blocks + actual_inv) >= block_limit:
            continue
        uid = item_idx + array_base

        block_name = item[0]

        is_mechanism = not any(keyword in block_name for keyword in building_keywords)
        if only_mechanisms and not is_mechanism:
            continue

        pos = item[1]
        look_or_rot = item[2]
        up_vector = item[3] if len(item) > 3 else None
        size = item[4]

        if (not isinstance(pos, list) or len(pos) < 3 or
            not isinstance(look_or_rot, list) or len(look_or_rot) < 3 or
            not isinstance(size, list) or len(size) < 3):
            continue

        try:
            _pp = [float(pos[0]), float(pos[1]), float(pos[2])]
        except (TypeError, ValueError):
            continue
        if not _good_pos(_pp):
            _STATS["skipped"] += 1
            continue
        pos_vec = Vector((_pp[0] - center[0], _pp[1] - center[1], _pp[2] - center[2]))

        if isinstance(up_vector, list) and len(up_vector) >= 3:
            look = Vector((float(look_or_rot[0]), float(look_or_rot[1]), float(look_or_rot[2])))
            up = Vector((float(up_vector[0]), float(up_vector[1]), float(up_vector[2])))

            right = look.cross(up)

            mat_rot = Matrix((
                (right.x, up.x, -look.x, 0.0),
                (right.y, up.y, -look.y, 0.0),
                (right.z, up.z, -look.z, 0.0),
                (0.0, 0.0, 0.0, 1.0)
            ))
            rot_vec = Vector((0, 0, 0))
        else:
            rot_vec = Vector((float(look_or_rot[0]), float(look_or_rot[1]), float(look_or_rot[2])))
            rx, ry, rz = math.radians(rot_vec.x), math.radians(rot_vec.y), math.radians(rot_vec.z)
            mat_rot = (Quaternion((1,0,0), rx) @ Quaternion((0,1,0), ry) @ Quaternion((0,0,1), rz)).to_matrix().to_4x4()

        mat_scale = Matrix.Diagonal((
            max(0.001, float(size[0])/2.0 - block_gap),
            max(0.001, float(size[1])/2.0 - block_gap),
            max(0.001, float(size[2])/2.0 - block_gap),
            1.0
        ))
        final_matrix = P @ (Matrix.Translation(pos_vec) @ mat_rot @ mat_scale) @ P_inv

        if use_color and len(item) > 6 and isinstance(item[6], list) and len(item[6]) >= 3:
            color_rgba = (_s2l(float(item[6][0]) / 255.0), _s2l(float(item[6][1]) / 255.0),
                          _s2l(float(item[6][2]) / 255.0), 1.0)
        else:
            color_rgba = (0.214, 0.214, 0.214, 1.0)

        is_wedge = "Wedge" in block_name
        base_verts, base_faces = (wedge_verts, wedge_faces) if is_wedge else (cube_verts, cube_faces)

        transparency_val = 0.0
        block_meta = {
            "N": block_name,
            "I": uid,
            "C": True,
            "A": item[5] if len(item) > 5 else True,
            "T": 0.0,
            "S": True,
            "O": _meta_o(pos_vec, mat_rot)
        }

        if len(item) > 7 and isinstance(item[7], list) and len(item[7]) > 0:
            metadata_dict = item[7][0]
            if isinstance(metadata_dict, dict):
                mvals = {k: v for k, v in metadata_dict.items() if k != "Transparency"}
                if mvals:
                    block_meta["M"] = mvals
                if "Transparency" in metadata_dict:
                    transparency_val = float(metadata_dict["Transparency"])
                    block_meta["T"] = transparency_val

        is_invisible_block = transparency_val >= 0.95
        if is_invisible_block and not import_invisible and not only_mechanisms:
            continue

        connections = array_inputs.get(uid, [])
        connection_string = encode_inputs(connections) if connections else ""

        meta_string = json.dumps(block_meta, separators=(',', ':'))

        if is_invisible_block:
            v_offset = len(inv_vertices)
            for v in base_verts:
                inv_vertices.append(final_matrix @ Vector(v))
            for f in base_faces:
                inv_faces.append([v_idx + v_offset for v_idx in f])
                inv_colors_store.append(color_rgba)
                inv_meta_store.append(meta_string)
                inv_connections_store.append(connection_string)
            actual_inv += 1
        else:
            v_offset = len(mesh_vertices)
            for v in base_verts:
                mesh_vertices.append(final_matrix @ Vector(v))
            for f in base_faces:
                mesh_faces.append([v_idx + v_offset for v_idx in f])
                block_colors_store.append(color_rgba)
                block_meta_store.append(meta_string)
                block_connections_store.append(connection_string)
            actual_blocks += 1

    print(f"[BABFT] Формат массив-массивов: видимых {actual_blocks}, невидимых {actual_inv}")
    return (mesh_vertices, mesh_faces, block_colors_store, block_meta_store, block_connections_store), (inv_vertices, inv_faces, inv_colors_store, inv_meta_store, inv_connections_store)


def import_legacy_format(filepath, block_limit, import_invisible, use_color, filter_precision, block_gap):
    with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
        raw_content = f.read().strip()

    if not raw_content:
        print("Ошибка: Файл пуст.")
        return

    if raw_content.startswith("[[") or raw_content.startswith("{"):
        print("Формат: Full JSON (legacy)")
        if not raw_content.endswith("}") and not raw_content.endswith("]"):
            raw_content += '}]}' if raw_content.count('{') > raw_content.count('}') else ']}'
        final_json_data = raw_content

    elif "/" in raw_content and ":" in raw_content:
        print("Формат: Simple Version (legacy)")
        virtual_blocks = []
        raw_slices = raw_content.split('/')

        for slice_str in raw_slices:
            if not slice_str: continue
            tokens = slice_str.split(':')
            if len(tokens) < 5: continue

            block_type = tokens[4].strip()
            color_str = "153,153,153" if tokens[2].strip() == "-" else tokens[2]

            block_dict = {
                "Name": block_type,
                "Position": tokens[0],
                "Rotation": tokens[1],
                "Color": color_str,
                "Size": tokens[3],
                "Transparency": "0.0"
            }
            virtual_blocks.append(block_dict)

        final_json_data = json.dumps({"Blocks": virtual_blocks})
    else:
        print("Неизвестный формат файла")
        return

    blocks_raw = extract_blocks(final_json_data)
    if not blocks_raw:
        print("Ошибка: Блоки не найдены.")
        return

    limit = min(len(blocks_raw), block_limit)

    cube_verts = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1), (-1,-1,1), (1,-1,1), (1,1,1), (-1,1,1)]
    cube_faces = [(0,1,2,3), (4,5,6,7), (0,1,5,4), (2,3,7,6), (1,2,6,5), (0,3,7,4)]
    wedge_verts = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1), (-1,-1,1), (1,-1,1)]
    wedge_faces = [(0,1,2,3), (0,1,5,4), (2,3,4,5), (0,3,4), (1,2,5)]

    mesh_vertices = []
    mesh_faces = []
    block_colors_store = []
    block_meta_store = []
    seen_blocks = set()

    P = Matrix(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, -1.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
    P_inv = P.inverted()

    vertex_offset = 0
    actual_blocks_rendered = 0

    for i in range(limit):
        b_txt = blocks_raw[i]

        trans_str = get_field(b_txt, "Transparency")
        if trans_str:
            trans_str = trans_str.replace(",", "").strip()
            transparency_val = float(trans_str)
        else:
            transparency_val = 0.0

        if transparency_val >= 0.95 and not import_invisible:
            continue

        pos = parse_vec_safe(get_field(b_txt, "Position"))
        rot = parse_vec_safe(get_field(b_txt, "Rotation"))
        size = parse_vec_safe(get_field(b_txt, "Size"))
        color_rgba = parse_color_fast(get_field(b_txt, "Color"), use_color)

        if size.x <= 0.0 or size.y <= 0.0 or size.z <= 0.0:
            continue

        if filter_precision != 6:
            block_hash = (round(pos.x, filter_precision), round(pos.y, filter_precision), round(pos.z, filter_precision),
                          round(rot.x, max(1, filter_precision - 1)), round(rot.y, max(1, filter_precision - 1)), round(rot.z, max(1, filter_precision - 1)),
                          round(size.x, filter_precision), round(size.y, filter_precision), round(size.z, filter_precision))

            if block_hash in seen_blocks: continue
            seen_blocks.add(block_hash)

        rx, ry, rz = math.radians(rot.x), math.radians(rot.y), math.radians(rot.z)
        mat_rot = (Quaternion((1,0,0), rx) @ Quaternion((0,1,0), ry) @ Quaternion((0,0,1), rz)).to_matrix().to_4x4()
        mat_scale = Matrix.Diagonal((max(0.00001, size.x/2.0 - block_gap), max(0.00001, size.y/2.0 - block_gap), max(0.00001, size.z/2.0 - block_gap), 1.0))

        final_matrix = P @ (Matrix.Translation(pos) @ mat_rot @ mat_scale) @ P_inv

        is_wedge = "Wedge" in b_txt or "Wedge" in (get_field(b_txt, "Name") or "")
        base_verts = wedge_verts if is_wedge else cube_verts
        base_faces = wedge_faces if is_wedge else cube_faces

        block_name = get_field(b_txt, "Name") or "Block"
        block_meta = {
            "N": block_name,
            "I": actual_blocks_rendered,
            "C": True,
            "A": True,
            "T": transparency_val,
            "S": True,
            "O": _meta_o(pos, mat_rot)
        }
        meta_string = json.dumps(block_meta, separators=(',', ':'))

        for v in base_verts:
            mesh_vertices.append(final_matrix @ Vector(v))
        for f in base_faces:
            mesh_faces.append([v_idx + vertex_offset for v_idx in f])
            block_colors_store.append(color_rgba)
            block_meta_store.append(meta_string)

        vertex_offset += len(base_verts)
        actual_blocks_rendered += 1

    build_mesh_obj(filepath, mesh_vertices, mesh_faces, block_colors_store, use_color, block_meta_store, suffix="")
    print(f"Legacy импорт завершен! Блоков: {actual_blocks_rendered}")

# butter format

def import_modern_format(filepath, block_limit, import_invisible, use_color, filter_precision, only_mechanisms, block_gap, data_dict=None):
    bpy.ops.ed.undo_push(message="Before BABFT Import")

    if data_dict is None:
        with open(filepath, "r", encoding="utf-8-sig", errors="ignore") as f:
            raw_content = f.read().strip()

        if not raw_content:
            print("Файл пуст")
            return

        try:
            parsed_json = json.loads(raw_content)
            data_dict = parsed_json.get("Data", parsed_json)
        except Exception as e:
            print(f"Ошибка парсинга JSON: {e}")
            return

    entries, plain, skipped = [], [], 0
    for bt, lst in data_dict.items():
        if not isinstance(lst, list):
            continue
        for inst in lst:
            if not isinstance(inst, dict):
                continue
            cf = inst.get("CFrame", [])
            try:
                pp = [float(cf[0]), float(cf[1]), float(cf[2])]
            except (TypeError, ValueError, IndexError):
                plain.append((bt, inst))
                continue
            if _good_pos(pp):
                entries.append(((bt, id(inst)), pp, inst))
            else:
                skipped += 1
    far_keys = _far_set([(k, p) for k, p, _ in entries])
    near, far = {}, {}
    for key, pp, inst in entries:
        (far if key in far_keys else near).setdefault(key[0], []).append(inst)
    for bt, inst in plain:
        near.setdefault(bt, []).append(inst)
    _STATS["skipped"] += skipped
    _STATS["far"] += len(far_keys)

    done = 0
    if near:
        done += _import_modern_group(filepath, near, block_limit, import_invisible, use_color,
                                     filter_precision, only_mechanisms, block_gap) or 0
    if far:
        done += _import_modern_group(filepath, far, max(1, block_limit - done), import_invisible, use_color,
                                     filter_precision, only_mechanisms, block_gap, suffix="_Far", hide=True) or 0
    bpy.ops.ed.undo_push(message="After BABFT Import")
    print(f"Modern импорт завершен! Блоков: {done}")
    return done


def _import_modern_group(filepath, data_dict, block_limit, import_invisible, use_color, filter_precision, only_mechanisms, block_gap, suffix="", hide=False):
    mesh_vertices, mesh_faces, block_colors_store, block_meta_store = [], [], [], []
    inv_vertices, inv_faces, inv_colors_store, inv_meta_store = [], [], [], []
    block_connections_store, inv_connections_store = [], []
    seen_blocks = set()
    actual_blocks, actual_inv = 0, 0

    P = Matrix(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, -1.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
    P_inv = P.inverted()

    cube_verts = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1), (-1,-1,1), (1,-1,1), (1,1,1), (-1,1,1)]
    cube_faces = [(0,1,2,3), (4,5,6,7), (0,1,5,4), (2,3,7,6), (1,2,6,5), (0,3,7,4)]
    wedge_verts = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1), (-1,-1,1), (1,-1,1)]
    wedge_faces = [(0,1,2,3), (0,1,5,4), (2,3,4,5), (0,3,4), (1,2,5)]

    building_keywords = ["Block", "Plate", "Truss", "Brick", "Pole", "Beam", "Wall"]

    positions = []
    for _inst_list in data_dict.values():
        if isinstance(_inst_list, list):
            for _i in _inst_list:
                _cf = _i.get("CFrame", []) if isinstance(_i, dict) else []
                if len(_cf) >= 3:
                    try:
                        _pp = [float(_cf[0]), float(_cf[1]), float(_cf[2])]
                    except (TypeError, ValueError):
                        continue
                    if _good_pos(_pp):
                        positions.append(_pp)
    center = _median_center(positions)

    for block_name, instances in data_dict.items():
        if not isinstance(instances, list): continue

        is_mechanism = not any(keyword in block_name for keyword in building_keywords)
        if only_mechanisms and not is_mechanism: continue

        for inst in instances:
            if not isinstance(inst, dict) or (actual_blocks + actual_inv) >= block_limit: break

            transparency_val = float(inst.get("Transparency", 0.0))
            is_invisible_block = transparency_val >= 0.95
            if is_invisible_block and not import_invisible and not only_mechanisms: continue

            cf = inst.get("CFrame", [])
            size_arr = inst.get("Size", [1.0, 1.0, 1.0])
            if len(cf) < 12 or len(size_arr) < 3: continue

            size_x, size_y, size_z = float(size_arr[0]), float(size_arr[1]), float(size_arr[2])
            if size_x <= 0.001 or size_y <= 0.001 or size_z <= 0.001: continue

            block_id = inst.get("ID", 0)
            if filter_precision != 6 and block_id != 0:
                if block_id in seen_blocks: continue
                seen_blocks.add(block_id)

            try:
                _pp = [float(cf[0]), float(cf[1]), float(cf[2])]
            except (TypeError, ValueError):
                continue
            if not _good_pos(_pp):
                _STATS["skipped"] += 1
                continue
            pos_vec = Vector((_pp[0] - center[0], _pp[1] - center[1], _pp[2] - center[2]))
            r00, r01, r02 = float(cf[3]), float(cf[4]), float(cf[5])
            r10, r11, r12 = float(cf[6]), float(cf[7]), float(cf[8])
            r20, r21, r22 = float(cf[9]), float(cf[10]), float(cf[11])

            mat_roblox_rot = Matrix(((r00, r01, r02, 0.0), (r10, r11, r12, 0.0), (r20, r21, r22, 0.0), (0.0, 0.0, 0.0, 1.0)))
            mat_scale = Matrix.Diagonal((max(0.001, size_x/2.0 - block_gap), max(0.001, size_y/2.0 - block_gap), max(0.001, size_z/2.0 - block_gap), 1.0))
            final_matrix = P @ (Matrix.Translation(pos_vec) @ mat_roblox_rot @ mat_scale) @ P_inv

            color_rgba = hex_to_rgb_linear(inst.get("Color", "999999")) if use_color else (0.214, 0.214, 0.214, 1.0)

            is_wedge = "Wedge" in block_name
            base_verts, base_faces = (wedge_verts, wedge_faces) if is_wedge else (cube_verts, cube_faces)

            cf_string = ":".join(f"{float(num):.4f}".rstrip('0').rstrip('.') for num in cf)
            block_pure_meta = {
                "N": block_name, "I": block_id, "C": inst.get("CanCollide", True), "A": inst.get("Anchored", True),
                "T": transparency_val, "S": inst.get("CastShadow", True), "O": cf_string
            }
            if inst.get("MValues"): block_pure_meta["M"] = inst["MValues"]
            if inst.get("Density") is not None: block_pure_meta["D"] = inst["Density"]
            meta_string = json.dumps(block_pure_meta, separators=(',', ':'))

            connections = []

            binds = inst.get("Binds")
            if isinstance(binds, dict):
                for target_id, bind_list in binds.items():
                    if isinstance(bind_list, list):
                        for bind_item in bind_list:
                            if isinstance(bind_item, dict):
                                connections.append((
                                    int(target_id),
                                    bind_item.get("type", ""),
                                    bind_item.get("val", -1)
                                ))
            elif isinstance(binds, list):
                for bind in binds:
                    if isinstance(bind, list) and len(bind) >= 2:
                        connections.append((
                            int(bind[0]),
                            str(bind[1]),
                            int(bind[2]) if len(bind) > 2 else -1
                        ))

            bind_table = inst.get("BindTable")
            if isinstance(bind_table, list):
                for bind in bind_table:
                    if isinstance(bind, list) and len(bind) >= 2:
                        connections.append((
                            int(bind[0]),
                            str(bind[1]),
                            int(bind[2]) if len(bind) > 2 else -1
                        ))

            bindings = inst.get("Bindings")
            if isinstance(bindings, list):
                for bind in bindings:
                    if isinstance(bind, dict):
                        connections.append((
                            bind.get("target", 0),
                            bind.get("name", ""),
                            bind.get("value", -1)
                        ))

            connection_string = encode_inputs(connections) if connections else ""

            if is_invisible_block:
                v_offset = len(inv_vertices)
                for v in base_verts: inv_vertices.append(final_matrix @ Vector(v))
                for f in base_faces:
                    inv_faces.append([v_idx + v_offset for v_idx in f])
                    inv_colors_store.append(color_rgba)
                    inv_meta_store.append(meta_string)
                    inv_connections_store.append(connection_string)
                actual_inv += 1
            else:
                v_offset = len(mesh_vertices)
                for v in base_verts: mesh_vertices.append(final_matrix @ Vector(v))
                for f in base_faces:
                    mesh_faces.append([v_idx + v_offset for v_idx in f])
                    block_colors_store.append(color_rgba)
                    block_meta_store.append(meta_string)
                    block_connections_store.append(connection_string)
                actual_blocks += 1

    for obj in (
        _tag_origin(build_mesh_obj(filepath, mesh_vertices, mesh_faces, block_colors_store, use_color, block_meta_store, block_connections_store, suffix=suffix), center),
        _tag_origin(build_mesh_obj(filepath, inv_vertices, inv_faces, inv_colors_store, use_color, inv_meta_store, inv_connections_store, suffix=suffix + "_Invisible"), center),
    ):
        if obj is not None and hide:
            obj.hide_set(True)

    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.shading.color_type = 'VERTEX'

    return actual_blocks + actual_inv

def _import_named_group(filepath, data_dict, block_limit, import_invisible, use_color, filter_precision, only_mechanisms, block_gap, suffix="", hide=False):
    print(f"[DEBUG] Начало import_named_dict_format, типов блоков: {len(data_dict)}")

    all_positions = []
    for block_type, instances in data_dict.items():
        if isinstance(instances, list):
            for inst in instances:
                if isinstance(inst, dict) and inst.get("Position"):
                    pos = parse_vec_safe(inst.get("Position"))
                    all_positions.append(pos)

    if all_positions:
        min_pos = Vector((
            min(p.x for p in all_positions),
            min(p.y for p in all_positions),
            min(p.z for p in all_positions)
        ))
        max_pos = Vector((
            max(p.x for p in all_positions),
            max(p.y for p in all_positions),
            max(p.z for p in all_positions)
        ))
        center_offset = (min_pos + max_pos) / 2.0 if _OPTS.get("center", False) else Vector((0, 0, 0))
        print(f"[BABFT] Центрирование: смещение {center_offset.x:.2f}, {center_offset.y:.2f}, {center_offset.z:.2f}")
    else:
        center_offset = Vector((0, 0, 0))

    mesh_vertices, mesh_faces, block_colors_store, block_meta_store = [], [], [], []
    inv_vertices, inv_faces, inv_colors_store, inv_meta_store = [], [], [], []
    block_connections_store, inv_connections_store = [], []
    seen_blocks = set()
    actual_blocks, actual_inv = 0, 0

    implicit_ids = {}
    n = 0
    for block_type, instances in data_dict.items():
        if isinstance(instances, list):
            for i in range(len(instances)):
                n += 1
                implicit_ids[(block_type, i)] = n

    print(f"[DEBUG] Сгенерировано {len(implicit_ids)} неявных ID")

    P = Matrix(((1.0, 0.0, 0.0, 0.0), (0.0, 0.0, -1.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
    P_inv = P.inverted()

    cube_verts = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1), (-1,-1,1), (1,-1,1), (1,1,1), (-1,1,1)]
    cube_faces = [(0,1,2,3), (4,5,6,7), (0,1,5,4), (2,3,7,6), (1,2,6,5), (0,3,7,4)]
    wedge_verts = [(-1,-1,-1), (1,-1,-1), (1,1,-1), (-1,1,-1), (-1,-1,1), (1,-1,1)]
    wedge_faces = [(0,1,2,3), (0,1,5,4), (2,3,4,5), (0,3,4), (1,2,5)]

    mechanism_types = {
        "Motor", "Servo", "Hinge", "Piston", "Spring", "Rocket", "Thruster",
        "Wheel", "Magnet", "Seat", "PilotSeat", "VehicleSeat", "Button", "Switch",
        "Glue", "Rope", "Rod", "Cannon", "Flamethrower", "WaterCannon",
        "Laser", "EMP", "Teleporter", "Portal", "Sign", "Spawner",
        "Balloon", "Parachute", "Wing", "Sail", "Anchor", "Propeller"
    }

    mech_top_fields = (
        "WheelTorque", "ServoTorque", "ServoSpeed",
        "Damping", "Stiffness", "MaxLength", "MinLength",
        "Length", "MatchRotation",
        "ExtendLength",
        "SecondaryPartPosition", "SecondaryPartRotation",
        "Text",
    )
    for block_name, instances in data_dict.items():
        if not isinstance(instances, list):
            continue

        if (actual_blocks + actual_inv) >= block_limit:
            print(f"[DEBUG] Достигнут лимит блоков: {block_limit}")
            break

        is_mechanism = block_name in mechanism_types

        print(f"[DEBUG] Обработка типа '{block_name}': {len(instances)} блоков, механизм={is_mechanism}")

        for inst_idx, inst in enumerate(instances):
            if not isinstance(inst, dict):
                continue

            if (actual_blocks + actual_inv) >= block_limit:
                break

            block_id = inst.get("ID", 0)
            if block_id == 0:
                block_id = implicit_ids.get((block_name, inst_idx), 0)

            inst_mech = is_mechanism
            if not inst_mech:
                if inst.get("BindTable") or inst.get("Binds") or inst.get("Bindings"):
                    inst_mech = True
                elif inst.get("NumberValues") or inst.get("BoolValues"):
                    inst_mech = True
                elif any(f in inst for f in mech_top_fields):
                    inst_mech = True

            if only_mechanisms and not inst_mech:
                continue

            try:
                transparency_val = float(inst.get("Transparency", 0.0))
            except (TypeError, ValueError):
                transparency_val = 0.0

            blocks_with_default_transparency = {"Sign", "Portal", "Spawner"}
            is_invisible_block = (transparency_val >= 0.95 and
                                  block_name not in blocks_with_default_transparency)

            if is_invisible_block and not import_invisible and not only_mechanisms:
                continue

            pos = parse_vec_safe(inst.get("Position"))
            pos = pos - center_offset
            rot = parse_vec_safe(inst.get("Rotation"))
            size = parse_vec_safe(inst.get("Size"))

            if size.x <= 0.0 or size.y <= 0.0 or size.z <= 0.0:
                size = Vector((2.0, 2.0, 2.0))

            if filter_precision != 6 and block_id != 0:
                if block_id in seen_blocks:
                    continue
                seen_blocks.add(block_id)

            # Преобразование координат: Roblox  Blender
            rx = math.radians(rot.x)
            ry = math.radians(rot.y)
            rz = math.radians(rot.z)
            mat_rot = (Quaternion((1,0,0), rx) @ Quaternion((0,1,0), ry) @ Quaternion((0,0,1), rz)).to_matrix().to_4x4()

            mat_scale = Matrix.Diagonal((
                max(0.00001, size.x/2.0 - block_gap),
                max(0.00001, size.y/2.0 - block_gap),
                max(0.00001, size.z/2.0 - block_gap),
                1.0
            ))
            final_matrix = P @ (Matrix.Translation(pos) @ mat_rot @ mat_scale) @ P_inv

            color_rgba = parse_color_fast(inst.get("Color"), use_color)

            is_wedge = "Wedge" in block_name
            base_verts = wedge_verts if is_wedge else cube_verts
            base_faces = wedge_faces if is_wedge else cube_faces

            m3 = mat_rot.to_3x3()
            cf_string = (
                f"{pos.x:.4f}:{pos.y:.4f}:{pos.z:.4f}:"
                f"{m3[0][0]:.6f}:{m3[0][1]:.6f}:{m3[0][2]:.6f}:"
                f"{m3[1][0]:.6f}:{m3[1][1]:.6f}:{m3[1][2]:.6f}:"
                f"{m3[2][0]:.6f}:{m3[2][1]:.6f}:{m3[2][2]:.6f}"
            )
            block_meta = {
                "N": block_name,
                "I": block_id,
                "C": inst.get("CanCollide", True),
                "A": inst.get("Anchored", True),
                "T": transparency_val,
                "S": inst.get("ShowShadow", True),
                "O": cf_string
            }

            mvals = {}
            if isinstance(inst.get("NumberValues"), dict) and inst["NumberValues"]:
                mvals.update(inst["NumberValues"])
            if isinstance(inst.get("BoolValues"), dict) and inst["BoolValues"]:
                mvals.update(inst["BoolValues"])

            for f in mech_top_fields:
                if f in inst:
                    mvals[f] = inst[f]

            if mvals:
                block_meta["M"] = mvals

            connections = inst.get("_inputs") or []
            connection_string = encode_inputs(connections) if connections else ""

            meta_string = json.dumps(block_meta, separators=(',', ':'))

            if is_invisible_block:
                v_offset = len(inv_vertices)
                for v in base_verts:
                    inv_vertices.append(final_matrix @ Vector(v))
                for f in base_faces:
                    inv_faces.append([v_idx + v_offset for v_idx in f])
                    inv_colors_store.append(color_rgba)
                    inv_meta_store.append(meta_string)
                    inv_connections_store.append(connection_string)
                actual_inv += 1
            else:
                v_offset = len(mesh_vertices)
                for v in base_verts:
                    mesh_vertices.append(final_matrix @ Vector(v))
                for f in base_faces:
                    mesh_faces.append([v_idx + v_offset for v_idx in f])
                    block_colors_store.append(color_rgba)
                    block_meta_store.append(meta_string)
                    block_connections_store.append(connection_string)
                actual_blocks += 1

    for obj in (
        build_mesh_obj(filepath, mesh_vertices, mesh_faces, block_colors_store, use_color, block_meta_store, block_connections_store, suffix=suffix),
        build_mesh_obj(filepath, inv_vertices, inv_faces, inv_colors_store, use_color, inv_meta_store, inv_connections_store, suffix=suffix + "_Invisible"),
    ):
        if obj is not None:
            obj["babft_origin_offset"] = [float(center_offset.x), float(center_offset.y), float(center_offset.z)]
            if hide:
                obj.hide_set(True)

    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.shading.color_type = 'VERTEX'

    print(f"[BABFT] Named-dict импорт завершён. Видимых: {actual_blocks}, Невидимых: {actual_inv}")
    return actual_blocks + actual_inv


def _vec3(value):
    try:
        if isinstance(value, (list, tuple)):
            v = [float(x) for x in value[:3]]
        elif isinstance(value, str):
            v = [float(n) for n in re.findall(r'-?\d+\.?\d*(?:[eE][+-]?\d+)?', value)][:3]
        else:
            return None
    except (TypeError, ValueError):
        return None
    return v if len(v) == 3 else None

def import_named_dict_format(filepath, data_dict, block_limit, import_invisible, use_color, filter_precision, only_mechanisms, block_gap):
    import statistics

    n = 0
    for lst in data_dict.values():
        if isinstance(lst, list):
            for inst in lst:
                n += 1
                if isinstance(inst, dict) and not inst.get("ID"):
                    inst["ID"] = n

    valid, skipped = [], 0
    for bt, lst in data_dict.items():
        if not isinstance(lst, list):
            continue
        for inst in lst:
            if not isinstance(inst, dict):
                continue
            pos = _vec3(inst.get("Position"))
            ok = pos is not None and all(math.isfinite(c) and abs(c) <= _MAX_COORD for c in pos)
            for key in ("Rotation", "Size"):
                if ok and inst.get(key) is not None:
                    v = _vec3(inst.get(key))
                    ok = v is not None and all(math.isfinite(c) and abs(c) <= _MAX_COORD for c in v)
            if ok:
                valid.append((bt, inst, pos))
            else:
                skipped += 1

    blocks = {}
    for bt, inst, pos in valid:
        vals = inst.get("NumberValues") if isinstance(inst.get("NumberValues"), dict) else {}
        blocks[inst["ID"]] = (vals, _inst_bind_entries(inst))
    resolved = _resolve_inputs(blocks, _OPTS.get("bind_mode", "OUT"))
    for bt, inst, pos in valid:
        inst["_inputs"] = resolved.get(inst["ID"], [])

    near, far = {}, {}
    if valid:
        med = [statistics.median(p[k] for _, _, p in valid) for k in range(3)]
        limit = _OPTS.get("far_distance", 2000.0)
        split = _OPTS.get("split_far", True)
        for bt, inst, pos in valid:
            is_far = split and max(abs(pos[k] - med[k]) for k in range(3)) > limit
            (far if is_far else near).setdefault(bt, []).append(inst)
    far_count = sum(len(v) for v in far.values())
    _STATS["skipped"] += skipped
    _STATS["far"] += far_count
    print(f"[BABFT] Пропущено блоков с мусорными координатами: {skipped}; далёких блоков: {far_count}")

    done = 0
    if near:
        done += _import_named_group(filepath, near, block_limit, import_invisible, use_color,
                                    filter_precision, only_mechanisms, block_gap) or 0
    if far:
        done += _import_named_group(filepath, far, max(1, block_limit - done), import_invisible, use_color,
                                    filter_precision, only_mechanisms, block_gap, suffix="_Far", hide=True) or 0
    return done


_DEFAULT_SIZES = {"Hinge": (1, 1, 1), "Chair": (2, 4, 2), "PilotSeat": (3, 5, 3)}


def _euler_cframe(pos, rot_deg):
    rx, ry, rz = (math.radians(float(a)) for a in rot_deg)
    m = (Matrix.Rotation(rx, 3, 'X') @ Matrix.Rotation(ry, 3, 'Y') @ Matrix.Rotation(rz, 3, 'Z'))
    return [float(pos[0]), float(pos[1]), float(pos[2])] + [m[r][c] for r in range(3) for c in range(3)]


def _rgb01_hex(c):
    try:
        return "".join("%02X" % max(0, min(255, int(round(float(v) * 255)))) for v in c[:3])
    except (TypeError, ValueError):
        return "999999"


def _num3(v, default=(0.0, 0.0, 0.0)):
    try:
        if isinstance(v, str):
            v = v.split(",")
        out = [float(x) for x in v[:3]]
        return out if len(out) == 3 else list(default)
    except (TypeError, ValueError):
        return list(default)


class _IdPool:
    def __init__(self, used):
        self.reserved = set(used)
        self.given = set()
        self.next = (max(self.reserved) if self.reserved else 0) + 1

    def take(self, wanted=None):
        if isinstance(wanted, int) and wanted not in self.given:
            self.given.add(wanted)
            return wanted
        while self.next in self.reserved or self.next in self.given:
            self.next += 1
        self.given.add(self.next)
        return self.next


def convert_hgh(parsed):
    entries = []
    used = []
    for bt, v in parsed.items():
        if bt in ("h", "v"):
            continue
        lst = v.get("L") if isinstance(v, dict) else v
        dflt = v.get("S") if isinstance(v, dict) else None
        if not isinstance(lst, list):
            continue
        for b in lst:
            if isinstance(b, dict) and isinstance(b.get("p"), list) and len(b["p"]) >= 3:
                entries.append((bt, b, dflt))
                if isinstance(b.get("i"), int):
                    used.append(b["i"])
    pool = _IdPool(used)
    out = {}
    for bt, b, dflt in entries:
        size = b.get("s")
        if not (isinstance(size, list) and len(size) >= 3):
            if isinstance(dflt, list) and len(dflt) >= 3:
                size = dflt
            else:
                size = list(_DEFAULT_SIZES.get(bt, (2, 2, 2)))
        inst = {
            "ID": pool.take(b.get("i")),
            "Transparency": float(b.get("t", 0.0) or 0.0),
            "Anchored": True,
            "CanCollide": b.get("C", True) is not False,
            "CastShadow": b.get("S", False) is True,
            "Color": _rgb01_hex(b["c"]) if isinstance(b.get("c"), list) else "999999",
            "CFrame": _euler_cframe(b["p"], _num3(b.get("r"))),
            "Size": [float(x) for x in size[:3]],
        }
        mv = {}
        for src in (b.get("x"), b.get("V"), b.get("n")):
            if isinstance(src, dict):
                mv.update(src)
        for k in ("Health", "Transparency"):
            mv.pop(k, None)
        if mv:
            inst["MValues"] = mv
        binds = []
        for e in b.get("b", []) or []:
            if isinstance(e, list) and len(e) >= 2:
                binds.append([e[0], e[1], e[2] if len(e) > 2 else -1])
        if binds:
            inst["Binds"] = binds
        out.setdefault(bt, []).append(inst)
    return out


def convert_bh2(raw):
    m = re.search(r"^\[Build\]\s*\nBuild=(.*)$", raw, re.M)
    if not m:
        return None
    parsed = json.loads(m.group(1))
    blocks = parsed.get("b", {})
    used = [x["i"] for l in blocks.values() if isinstance(l, list) for x in l
            if isinstance(x, dict) and isinstance(x.get("i"), int)]
    pool = _IdPool(used)
    out = {}
    for bt, lst in blocks.items():
        if not isinstance(lst, list):
            continue
        for b in lst:
            if not isinstance(b, dict) or "p" not in b:
                continue
            size = _num3(b.get("sz"), _DEFAULT_SIZES.get(bt, (2, 2, 2)))
            out.setdefault(bt, []).append({
                "ID": pool.take(b.get("i")),
                "Transparency": 0.0, "Anchored": True, "CanCollide": True, "CastShadow": True,
                "Color": _rgb01_hex(_num3(b.get("cl"), (0.6, 0.6, 0.6))),
                "CFrame": _euler_cframe(_num3(b["p"]), _num3(b.get("r"))),
                "Size": size,
            })
    return out

_COMPACT_MAT_COLORS = {
    "PlasticBlock": "A5A5A5", "WoodBlock": "8B5A2B", "MetalBlock": "808080", "ConcreteBlock": "7F7F7F",
    "GlassBlock": "C0C0FF", "NeonBlock": "FF00FF", "GrassBlock": "228B22", "IceBlock": "87CEEB",
    "FabricBlock": "DDA0DD", "MarbleBlock": "F5F5DC", "GoldBlock": "FFD700", "CoalBlock": "1C1C1C",
    "ObsidianBlock": "0F0F0F", "TitaniumBlock": "C0C0C0", "SmoothWoodBlock": "A0725F",
}
_COMPACT_WALLS = "/\\[](){}@"


def _compact_state_table():
    b64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    table, i = {}, 0
    for anch in (False, True):
        for coll in (False, True):
            for shad in (False, True):
                for tr in (0.0, 0.25, 0.5, 0.75, 1.0):
                    table[b64[i]] = (anch, coll, shad, tr)
                    i += 1
    return table


def is_compact(raw):
    head = raw[:200].lstrip()
    return head.startswith("#BlockTypes:") or ("#BlockTypes:" in raw[:2000] and raw.lstrip().startswith("#"))


def _euler_cframe_zyx(pos, rot_deg):
    rx, ry, rz = (math.radians(float(a)) for a in rot_deg)
    m = (Matrix.Rotation(rz, 3, 'Z') @ Matrix.Rotation(ry, 3, 'Y') @ Matrix.Rotation(rx, 3, 'X'))
    return [float(pos[0]), float(pos[1]), float(pos[2])] + [m[r][c] for r in range(3) for c in range(3)]


_COMPACT_BOOL_KEYS = {"NoWelds", "ReverseRotation", "ReverseSpin", "Forward", "MatchRotation", "ShowCrosshairs"}


def _compact_value(k, v):
    v = v.strip()
    try:
        x = int(v)
    except ValueError:
        try:
            x = float(v)
        except ValueError:
            return v
    return bool(x) if k in _COMPACT_BOOL_KEYS and x in (0, 1) else x


_RE_BIND_GROUP = re.compile(r"^(?:([FUDLR])|<([^>]+)>)(.+)$")


def parse_compact_binds(text, block_name):
    out = []
    if text[:1].isdigit():
        for part in text.split(";"):
            m = re.match(r"^(?:\d+(?=[+-]))?([+-]?)(\d+)[A-Za-z]?$", part.strip())
            if not m:
                continue
            plus = m.group(1) != "-"
            if block_name == "Servo":
                bind = "BindRight" if plus else "BindLeft"
            elif block_name in ("Piston", "Motor", "BackWheel", "Wheel", "FrontWheel"):
                bind = "BindUp" if plus else "BindDown"
            else:
                bind = "BindFire" if plus else "BindDown"
            out.append([int(m.group(2)), bind, -1])
        return out
    for group in text.split(";"):
        m = _RE_BIND_GROUP.match(group.strip())
        if not m:
            if group.strip():
                print(f"[BABFT] Compact: не разобрана группа связей {group!r}")
            continue
        bind = CODE_BIND[m.group(1)] if m.group(1) else m.group(2)
        for item in m.group(3).split(","):
            src, _, key = item.partition(":")
            try:
                out.append([int(src), bind, int(key) if key else -1])
            except ValueError:
                print(f"[BABFT] Compact: не разобрана связь {item!r}")
    return out


def _compact_unesc(s):
    from urllib.parse import unquote
    return unquote(s)


def _compact_typed(tok):
    if tok in ("T", "F"):
        return tok == "T"
    for cast in (int, float):
        try:
            return cast(tok)
        except ValueError:
            pass
    if tok.startswith("~"):
        try:
            return json.loads(_compact_unesc(tok[1:]))
        except ValueError:
            pass
    return _compact_unesc(tok)


def parse_compact_mvalues(text, schema):
    if text.startswith("!"):
        out = {}
        for tok in text[1:].split(","):
            k, sep, v = tok.partition(":")
            if sep:
                out[_compact_unesc(k)] = _compact_typed(v)
        return out
    if not schema:
        return {}
    keys, packed = schema
    if packed:
        return {k: c == "1" for k, c in zip(keys, text)}
    return {k: _compact_typed(v) for k, v in zip(keys, text.split(","))}


def convert_compact(raw):
    types, default_state, default_color, colors = [], "j", None, {}
    pos_delta, prev_pos = False, [0.0, 0.0, 0.0]
    body = []
    version, mschema = 1, {}
    for line in raw.replace("\r", "").split("\n"):
        t = line.strip()
        if t.startswith("#PosMode:"):
            pos_delta = t[9:].strip().upper().startswith("D")
        elif t.startswith("#BlockTypes:"):
            types = [x.strip() for x in t[12:].split(",")]
        elif t.startswith("#Ver:"):
            version = int(t[5:].strip() or 1)
        elif t.startswith("#MSchema:"):
            for part in t[9:].split(";"):
                tid_s, sep, keys_s = part.partition("=")
                if sep:
                    packed = keys_s.startswith("*")
                    keys = [_compact_unesc(k) for k in keys_s.lstrip("*").split(",")]
                    mschema[int(tid_s)] = (keys, packed)
        elif t.startswith("#DefaultState:"):
            default_state = t[14:].strip()
        elif t.startswith("#DefaultColor:"):
            default_color = t[14:].strip()
        elif t.startswith("#ColorCodes:"):
            for pair in t[12:].split(","):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    colors[k.strip()] = v.strip()
        elif t.startswith("#"):
            continue
        else:
            body.append(t)
    states = _compact_state_table()
    full_refs, comp_refs = {}, {}

    def num(tok, field, dflt):
        tok = tok.strip()
        if not tok:
            return dflt, None
        if len(tok) == 1 and tok.isalpha():
            return comp_refs.get(tok, dflt), None
        try:
            return float(tok), None
        except ValueError:
            pass
        mk, core = None, tok
        if core[-1].isalpha():
            mk, core = core[-1], core[:-1]
        elif core[0].isalpha():
            mk, core = core[0], core[1:]
        try:
            return float(core), mk
        except ValueError:
            return dflt, mk

    def vec(text, field, dflt):
        t = text.strip()
        if len(t) == 1 and t.isalpha():
            return list(full_refs.get((field, t), [dflt] * 3))
        out = []
        parts = t.split(",")
        for i in range(3):
            v, mk = num(parts[i] if i < len(parts) else "", field, dflt)
            out.append(v)
            if mk:
                comp_refs[mk] = v
        if len(t) > 1 and t[-1].isalpha():
            full_refs[(field, t[-1])] = list(out)
        return out

    def field_end(blk, start):
        ends = [blk.find(w, start + 1) for w in _COMPACT_WALLS]
        ends = [e for e in ends if e != -1]
        return min(ends) if ends else len(blk)

    def colorhex(name, val):
        if val:
            val = colors.get(val, val) if len(val) == 1 else val
            if len(val) == 6:
                return val.upper()
        base = default_color if default_color else _COMPACT_MAT_COLORS.get(name, "A5A5A5")
        return base.upper() if len(base) == 6 else "A5A5A5"

    out, n = {}, 0
    for blk in "".join(body).split("_"):
        blk = blk.strip()
        sl = blk.find("/")
        if sl == -1:
            continue
        try:
            tid = int(blk[:sl].strip())
        except ValueError:
            continue
        name = types[tid] if 0 <= tid < len(types) else f"UnknownType{tid}"
        bi = blk.find("]")
        binds_txt = blk[bi + 1:] if bi != -1 else ""
        rest = blk[:bi] if bi != -1 else blk
        ai = rest.find("@")
        mv_txt = rest[ai + 1:] if ai != -1 else ""
        head = rest[:ai] if ai != -1 else rest
        f = {}
        for ch, key in (("/", "pos"), ("\\", "rot"), ("[", "size")):
            a = head.find(ch)
            if a != -1:
                f[key] = head[a + 1:field_end(head, a)]
        pos = vec(f.get("pos", ""), "world", 0.0)
        if pos_delta:
            pos = [round(prev_pos[k] + pos[k], 6) for k in range(3)]
            prev_pos = pos
        rot = vec(f["rot"], "rotate", 0.0) if "rot" in f else [0.0, 0.0, 0.0]
        size = vec(f["size"], "scale", 2.0) if "size" in f else [2.0, 2.0, 2.0]
        a = head.find("(")
        code = head[a + 1:field_end(head, a)].strip() if a != -1 else ""
        anch, coll, shad, tr = states.get(code) or states.get(default_state) or (True, True, True, 0.0)
        a = head.find("{")
        cv = head[a + 1:field_end(head, a)].strip() if a != -1 else ""
        extra = {}
        for ch in (")", "}"):
            a = head.find(ch)
            if a != -1:
                try:
                    extra[ch] = float(head[a + 1:field_end(head, a)])
                except ValueError:
                    pass
        tr = extra.get("}", tr)
        n += 1
        inst = {
            "ID": n, "Transparency": tr, "Anchored": anch, "CanCollide": coll, "CastShadow": shad,
            "Color": colorhex(name, cv), "CFrame": _euler_cframe_zyx(pos, rot),
            "Size": [max(0.001, abs(v)) for v in size],
        }
        if ")" in extra:
            inst["Density"] = extra[")"]
        if ai != -1 and version >= 2:
            mv = parse_compact_mvalues(mv_txt, mschema.get(tid))
            if mv:
                inst["MValues"] = mv
        elif mv_txt:
            mv, last = {}, None
            for tok in mv_txt.split(","):
                if ":" in tok:
                    k, v = tok.split(":", 1)
                    last = k.strip()
                    mv[last] = v
                elif last is not None:
                    mv[last] += "," + tok
            inst["MValues"] = {k: _compact_value(k, v) for k, v in mv.items()}
        if binds_txt:
            binds = parse_compact_binds(binds_txt.strip(), name)
            if binds:
                inst["Binds"] = binds
        out.setdefault(name, []).append(inst)
    return out

def _finish_view(use_color):
    if not use_color:
        return
    for area in bpy.context.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    space.shading.color_type = 'VERTEX'


def execute_unified_import(filepath, block_limit, import_invisible, use_color, filter_precision, only_mechanisms, block_gap):
    bpy.ops.ed.undo_push(message="Before BABFT Import")

    with open(filepath, "r", encoding="utf-8-sig", errors="ignore") as f:
        raw_content = f.read().strip()

    if not raw_content:
        print("[BABFT] Ошибка: Файл пуст")
        return

    _OPTS["bind_mode"] = "OUT"
    if is_compact(raw_content):
        data = convert_compact(raw_content)
        if data:
            print(f"[BABFT] Детектирован: Compact ({sum(len(v) for v in data.values())} блоков)")
            import_modern_format(filepath, block_limit, import_invisible, use_color, filter_precision,
                                 only_mechanisms, block_gap, data_dict=data)
            _finish_view(use_color)
            bpy.ops.ed.undo_push(message="After BABFT Import")
            print("[BABFT] ✓ Импорт завершён")
            return
    if raw_content.startswith("BuilderHub_") or "\n[Build]\nBuild=" in raw_content[:4000]:
        try:
            data = convert_bh2(raw_content)
        except Exception as e:
            data = None
            print(f"[BABFT] BH2: ошибка разбора: {e}")
        if data:
            print("[BABFT] Детектирован: BuilderHub BH2 (p/r Euler/sz/cl)")
            import_modern_format(filepath, block_limit, import_invisible, use_color, filter_precision,
                                 only_mechanisms, block_gap, data_dict=data)
            _finish_view(use_color)
            bpy.ops.ed.undo_push(message="After BABFT Import")
            print("[BABFT] ✓ Импорт завершён")
            return
    if raw_content.startswith("LP_META"):
        _OPTS["bind_mode"] = "BOTH"
        print("[BABFT] Детектирован: LP (LuckyPro) формат")
        lp_build_marker = "LP_BUILD\n"
        if lp_build_marker in raw_content:
            json_start = raw_content.index(lp_build_marker) + len(lp_build_marker)
            raw_content = raw_content[json_start:].strip()
            print("[BABFT] Извлечен JSON из LP формата")
        else:
            print("[BABFT] Ошибка: LP_BUILD маркер не найден")
            return

    try:
        parsed_json = json.loads(raw_content)
    except json.JSONDecodeError as e:
        print(f"[BABFT] JSON parse error: {e}")
        print("[BABFT] Детектирован: Legacy format")
        import_legacy_format(filepath, block_limit, import_invisible, use_color, filter_precision, block_gap)
        bpy.ops.ed.undo_push(message="After BABFT Import")
        print("[BABFT] ✓ Импорт завершён")
        return

    if isinstance(parsed_json, dict) and parsed_json.get("h") == "HGH":
        print(f"[BABFT] Детектирован: HGH v{parsed_json.get('v')} (p/r/c/s, b на получателе)")
        data = convert_hgh(parsed_json)
        import_modern_format(filepath, block_limit, import_invisible, use_color, filter_precision,
                             only_mechanisms, block_gap, data_dict=data)
        _finish_view(use_color)
        bpy.ops.ed.undo_push(message="After BABFT Import")
        print("[BABFT] ✓ Импорт завершён")
        return

    if isinstance(parsed_json, list) and len(parsed_json) >= 2:
        first = parsed_json[0]
        second = parsed_json[1]
        if (isinstance(first, list) and len(first) > 0 and
            isinstance(first[0], str) and
            isinstance(second, dict)):
            print("[BABFT] Детектирован: Named dict [names, data] (Delta/Rusty формат)")
            import_named_dict_format(filepath, second, block_limit, import_invisible, use_color,
                                     filter_precision, only_mechanisms, block_gap)
            bpy.ops.ed.undo_push(message="After BABFT Import")
            print("[BABFT] ✓ Импорт завершён")
            return

    if isinstance(parsed_json, dict) and not parsed_json.get("Data"):
        has_named_dict = False
        for key, value in parsed_json.items():
            if isinstance(value, list) and len(value) > 0 and isinstance(value[0], dict):
                if "Position" in value[0] and "Rotation" in value[0]:
                    has_named_dict = True
                    break

        if has_named_dict:
            print("[BABFT] Детектирован: Named dict без имен (LP формат)")
            import_named_dict_format(filepath, parsed_json, block_limit, import_invisible, use_color,
                                     filter_precision, only_mechanisms, block_gap)
            bpy.ops.ed.undo_push(message="After BABFT Import")
            print("[BABFT] ✓ Импорт завершён")
            return

    if isinstance(parsed_json, list) and len(parsed_json) > 0:
        first_item = parsed_json[0]
        if (isinstance(first_item, list) and len(first_item) >= 5 and
            isinstance(first_item[0], str) and
            isinstance(first_item[1], list) and len(first_item[1]) == 3):

            print("[BABFT] Детектирован: Array-Array format (апачик.Build)")
            for suffix, hide, idxs in _array_groups(parsed_json):
                visible_data, invisible_data = import_array_format(filepath, block_limit, use_color, block_gap, import_invisible, only_mechanisms, only_idx=idxs)
                center = _STATS.get("center", (0, 0, 0))
                for data, sfx in ((visible_data, suffix), (invisible_data, suffix + "_Invisible")):
                    if data:
                        verts, faces, cols, metas, conns = data
                        obj = _tag_origin(build_mesh_obj(filepath, verts, faces, cols, use_color, metas, conns, suffix=sfx), center)
                        if obj is not None and hide:
                            obj.hide_set(True)

            if use_color:
                for area in bpy.context.screen.areas:
                    if area.type == 'VIEW_3D':
                        for space in area.spaces:
                            if space.type == 'VIEW_3D':
                                space.shading.color_type = 'VERTEX'

            bpy.ops.ed.undo_push(message="After BABFT Import")
            print("[BABFT] ✓ Импорт завершён")
            return

    if isinstance(parsed_json, dict):
        has_cframe = "Data" in parsed_json
        if not has_cframe:
            for v in list(parsed_json.values())[:5]:
                if isinstance(v, list) and any("CFrame" in str(x) for x in v[:1]):
                    has_cframe = True
                    break
        if has_cframe:
            print("[BABFT] Детектирован: Modern JSON format (CFrame)")
            import_modern_format(filepath, block_limit, import_invisible, use_color, filter_precision, only_mechanisms, block_gap)

            if use_color:
                for area in bpy.context.screen.areas:
                    if area.type == 'VIEW_3D':
                        for space in area.spaces:
                            if space.type == 'VIEW_3D':
                                space.shading.color_type = 'VERTEX'

            bpy.ops.ed.undo_push(message="After BABFT Import")
            print("[BABFT] ✓ Импорт завершён")
            return

    print("[BABFT] Неизвестный JSON формат, пробуем Legacy")
    import_legacy_format(filepath, block_limit, import_invisible, use_color, filter_precision, block_gap)
    bpy.ops.ed.undo_push(message="After BABFT Import")
    print("[BABFT] ✓ Импорт завершён")

class IMPORT_OT_babft_unified(bpy.types.Operator, ImportHelper):
    bl_idname = "import_scene.babft_unified"
    bl_label = "BABFT Universal Import v1.2"
    filename_ext = ".build"
    filter_glob: bpy.props.StringProperty(default="*.build;*.txt;*.hgh", options={'HIDDEN'})

    block_limit: bpy.props.IntProperty(name="Лимит блоков", default=90000, min=1, max=2500000)
    filter_precision: bpy.props.IntProperty(name="Фильтр дубликатов", default=6, min=1, max=6,
                                            description="1-5: точность округления, 6: отключить")
    import_invisible: bpy.props.BoolProperty(name="Импорт невидимых", default=True)
    use_color: bpy.props.BoolProperty(name="Использовать цвета", default=True)
    only_mechanisms: bpy.props.BoolProperty(name="Только механизмы", default=False)
    block_gap: bpy.props.FloatProperty(name="Зазор между блоками", default=0.0005, min=0.0, max=0.1)
    array_id_base: bpy.props.IntProperty(name="Array: ID первого блока", default=1, min=0, max=1,
                                         description="Array-формат: нумерация блоков в связях (0 или 1). Как в экспортёре")
    array_links: bpy.props.EnumProperty(name="Array: кто хранит связь", default='OUT',
                                        items=[('OUT', "Источник перечисляет цели", ""),
                                               ('IN', "Получатель перечисляет источники", ""),
                                               ('BOTH', "Обе стороны", "")],
                                        description="Array-формат: как записаны связи в файле. Как в экспортёре")
    center_build: bpy.props.BoolProperty(name="Центровать постройку", default=False,
                                         description="Сдвинуть постройку к началу координат (смещение запоминается, экспортёр вернёт его). Выключено: исходные координаты")
    split_far: bpy.props.BoolProperty(name="Отделять далёкие блоки", default=True,
                                      description="Блоки дальше заданного расстояния от основной постройки уходят в отдельный скрытый объект _Far")
    far_distance: bpy.props.FloatProperty(name="Расстояние отделения", default=2000.0, min=10.0, max=1.0e7,
                                          description="Расстояние от медианы позиций (в студах)")
    apply_materials: bpy.props.BoolProperty(name="Применять материалы", default=True,
                                            description="Назначить материалы по имени блока и включить Material Preview")
    retract_pistons: bpy.props.BoolProperty(name="Задвинуть поршни", default=False,
                                            description="Найти подвижную часть каждого поршня и сдвинуть её к постройке (вертекс-группа PISTON_n_moving)")
    files: bpy.props.CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: bpy.props.StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})

    def invoke(self, context, event):
        if (self.filepath and os.path.isfile(self.filepath)) or len(self.files):
            return self.invoke_popup(context)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="Основные параметры:", icon='PROPERTIES')
        box.prop(self, "block_limit")
        box.prop(self, "filter_precision")
        box.prop(self, "block_gap")
        box = layout.box()
        box.label(text="Опции импорта:", icon='MODIFIER')
        box.prop(self, "import_invisible")
        box.prop(self, "use_color")
        box.prop(self, "only_mechanisms")
        box.prop(self, "apply_materials")
        box.prop(self, "array_id_base")
        box.prop(self, "array_links")
        box.prop(self, "center_build")
        box.prop(self, "split_far")
        if self.split_far:
            box.prop(self, "far_distance")
        box.prop(self, "retract_pistons")

    def execute(self, context):
        _OPTS["materials"] = self.apply_materials
        _OPTS["split_far"] = self.split_far
        _OPTS["center"] = self.center_build
        _OPTS["array_id_base"] = self.array_id_base
        _OPTS["array_links"] = self.array_links
        _OPTS["far_distance"] = self.far_distance
        paths = []
        if self.files and self.directory:
            paths = [os.path.join(self.directory, f.name) for f in self.files if f.name]
        if not paths and self.filepath:
            paths = [self.filepath]
        done = 0
        for path in paths:
            name = os.path.basename(path)
            try:
                before = len(bpy.data.objects)
                names_before = {o.name for o in bpy.data.objects}
                _STATS["skipped"] = _STATS["far"] = 0
                execute_unified_import(
                    path, self.block_limit, self.import_invisible,
                    self.use_color, self.filter_precision, self.only_mechanisms, self.block_gap
                )
                if self.retract_pistons and babft_pistons is not None:
                    new_objs = [o for o in bpy.data.objects if o.name not in names_before and o.type == 'MESH']
                    n_p = babft_pistons.retract_scene(new_objs)
                    if n_p:
                        self.report({'INFO'}, f"{name}: поршней задвинуто {n_p}")
                if len(bpy.data.objects) > before:
                    done += 1
                    if _STATS["skipped"] or _STATS["far"]:
                        self.report({'WARNING'}, f"{name}: пропущено мусорных блоков {_STATS['skipped']}, "
                                                 f"далёких отделено {_STATS['far']} (объект *_Far скрыт)")
                else:
                    self.report({'WARNING'}, f"{name}: ничего не импортировано (см. консоль)")
            except Exception as e:
                import traceback
                traceback.print_exc()
                self.report({'ERROR'}, f"{name}: {e}")
        if not done:
            return {'CANCELLED'}
        if self.apply_materials:
            _viewport_material(context)
        self.report({'INFO'}, f"Импортировано файлов: {done} из {len(paths)}")
        return {'FINISHED'}

class BABFT_OT_load_materials(bpy.types.Operator):
    bl_idname = "babft.load_materials"
    bl_label = "Загрузить материалы BABFT"
    bl_description = "Создать в файле все материалы BABFT из папки materials аддона"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        if babft_materials is None:
            self.report({'ERROR'}, "Модуль материалов не найден")
            return {'CANCELLED'}
        count = 0
        for mid in babft_materials.material_ids():
            if babft_materials.get_material(mid):
                count += 1
        self.report({'INFO'}, f"Материалов BABFT: {count}")
        return {'FINISHED'}

def menu_layout_func(self, context):
    self.layout.operator(IMPORT_OT_babft_unified.bl_idname, text="BABFT Universal Importer v1.2 (.build)")
    self.layout.operator(BABFT_OT_load_materials.bl_idname, text="BABFT: загрузить материалы")

class VIEW3D_PT_babft(bpy.types.Panel):
    bl_label = "BABFT"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "BABFT"

    def draw(self, context):
        col = self.layout.column(align=True)
        col.operator(IMPORT_OT_babft_unified.bl_idname, text="Импорт .build (можно несколько)", icon='IMPORT')
        col.operator(BABFT_OT_load_materials.bl_idname, text="Загрузить материалы", icon='MATERIAL')

_classes = [IMPORT_OT_babft_unified, BABFT_OT_load_materials, VIEW3D_PT_babft]

if hasattr(bpy.types, "FileHandler"):
    from bpy_extras.io_utils import poll_file_object_drop

    class IO_FH_babft_build(bpy.types.FileHandler):
        bl_idname = "IO_FH_babft_build"
        bl_label = "BABFT Build"
        bl_import_operator = "import_scene.babft_unified"
        bl_file_extensions = ".build;.txt;.hgh"

        @classmethod
        def poll_drop(cls, context):
            return poll_file_object_drop(context)

    _classes.append(IO_FH_babft_build)
