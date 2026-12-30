import bpy
import os
import json

COLOR_ATTR = "BABFT_Color"
PREFIX = "BABFT_"
_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".tga", ".bmp", ".tif", ".tiff")
_ADDON_DIR = os.path.dirname(os.path.abspath(__file__))
BUILTIN_DIR = os.path.join(_ADDON_DIR, "materials")

_template = None


def _user_dir():
    try:
        return bpy.utils.user_resource('DATAFILES', path="babft_materials")
    except Exception:
        return ""


def _find(folder, stem):
    for e in _EXTS:
        p = os.path.join(folder, stem + e)
        if os.path.isfile(p):
            return p
    return None


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def scan():
    found = {}
    for root in (BUILTIN_DIR, _user_dir()):
        if not root or not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            d = os.path.join(root, name)
            if name.startswith(("_", ".")) or not os.path.isdir(d):
                continue
            if _find(d, "albedo"):
                found[name] = d
    return found


def material_ids():
    return list(scan().keys())


def _load_image(path, name, colorspace, pack):
    img = bpy.data.images.get(name)
    if img is None:
        img = bpy.data.images.load(path, check_existing=False)
        img.name = name
        try:
            img.colorspace_settings.name = colorspace
        except Exception:
            pass
        if pack:
            img.pack()
    return img


def _socket(sockets, ident):
    for s in sockets:
        if s.identifier == ident:
            return s
    return None


def _build(mat_id, folder, pack):
    global _template
    if _template is None:
        _template = _read_json(os.path.join(BUILTIN_DIR, "_template.json"), None)
        if _template is None:
            raise RuntimeError("BABFT: не найден materials/_template.json")
    tpl = _template
    cfg = _read_json(os.path.join(folder, "material.json"), {})

    mat = bpy.data.materials.new(PREFIX + mat_id)
    if mat.node_tree is None:
        mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = 'DITHERED'
    elif hasattr(mat, "blend_method"):
        mat.blend_method = 'HASHED'

    paths = {
        "tex_albedo": (_find(folder, "albedo"), "sRGB"),
        "tex_normal": (_find(folder, "normal"), "Non-Color"),
        "tex_orm": (_find(folder, "orm"), "Non-Color"),
        "tex_tile": (_find(os.path.join(BUILTIN_DIR, "_shared"), "tile"), "Non-Color"),
    }
    skipped = set()
    created = {}
    for nd in tpl["nodes"]:
        name = nd["name"]
        if name in paths and not paths[name][0]:
            skipped.add(name)
            continue
        try:
            node = nt.nodes.new(nd["type"])
        except Exception:
            skipped.add(name)
            continue
        node.name = name
        if nd.get("label"):
            node.label = nd["label"]
        if nd["type"] == "NodeComment":
            try:
                node.text = nd.get("text", "")
            except Exception:
                pass
        if "width" in nd:
            node.width = nd["width"]
        props = nd["props"]
        for key in sorted(props, key=lambda k: k not in ("data_type", "mode")):
            try:
                setattr(node, key, props[key])
            except Exception:
                pass
        for ident, v in nd["inputs"].items():
            s = _socket(node.inputs, ident)
            if s is not None:
                try:
                    s.default_value = v
                except Exception:
                    pass
        created[name] = (node, nd)

    for name, (node, nd) in created.items():
        if nd["parent"] in created:
            node.parent = created[nd["parent"]][0]
    for name, (node, nd) in created.items():
        node.location = nd["loc"]

    for role, (path, cs) in paths.items():
        if role in created:
            created[role][0].image = _load_image(
                path, f"babft_{mat_id}_{role[4:]}" if role != "tex_tile" else "babft__tile", cs, pack)

    if "vcol" in created:
        created["vcol"][0].layer_name = COLOR_ATTR
    if "normal_map" in created:
        created["normal_map"][0].inputs[0].default_value = float(cfg.get("normal_strength", 2.0))

    for fn, fs, tn, ts in tpl["links"]:
        if fn in created and tn in created:
            a = _socket(created[fn][0].outputs, fs)
            b = _socket(created[tn][0].inputs, ts)
            if a is not None and b is not None:
                nt.links.new(a, b)
    mat["babft_id"] = mat_id
    mat["babft_label"] = cfg.get("label", mat_id)
    return mat


def get_material(mat_id, pack=True):
    name = PREFIX + mat_id
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    folder = scan().get(mat_id)
    if folder is None:
        return None
    return _build(mat_id, folder, pack)


_rules = None
_block_cache = {}


def reload_rules():
    global _rules
    _rules = []
    _block_cache.clear()
    for root in (_user_dir(), BUILTIN_DIR):
        if not root:
            continue
        data = _read_json(os.path.join(root, "_blockmap.json"), {})
        for rule in data.get("rules", []):
            if isinstance(rule, (list, tuple)) and len(rule) == 2:
                _rules.append((str(rule[0]).lower(), str(rule[1])))


def material_for_block(block_name):
    if _rules is None:
        reload_rules()
    if block_name in _block_cache:
        return _block_cache[block_name]
    low = (block_name or "").lower()
    res = None
    known = scan()
    for key, mid in _rules:
        if key in low and mid in known:
            res = mid
            break
    _block_cache[block_name] = res
    return res


def assign_materials(obj, face_ids):
    me = obj.data
    if len(face_ids) != len(me.polygons):
        return 0
    slots = {}
    for fid in dict.fromkeys(face_ids):
        if fid is None:
            continue
        mat = get_material(fid)
        if mat is None:
            continue
        me.materials.append(mat)
        slots[fid] = len(me.materials) - 1
    default = 0
    if any(f not in slots for f in face_ids):
        me.materials.append(None)
        default = len(me.materials) - 1
    me.polygons.foreach_set("material_index", [slots.get(f, default) for f in face_ids])
    me.update()
    return len(slots)
