import json
import numpy as np
from collections import deque, Counter

EPS = 0.05
HEAD = 0.2
BASE_GAPS = (0.15, 0.3, 0.55, 0.75)
CELL = 8.0
ROTOR_GAP = (0.2, 0.6)
BARRIER = {"Piston", "Hinge", "Servo", "Spring", "Motor"}


def _meta(me, f):
    parts, i = [], 0
    while True:
        a = me.attributes.get("BABFT_IslandMeta" if i == 0 else f"BABFT_IslandMeta_{i}")
        if a is None:
            break
        v = a.data[f].value
        parts.append(v if isinstance(v, bytes) else str(v).encode("utf-8"))
        i += 1
    try:
        return json.loads(b"".join(parts).decode("utf-8", "ignore").strip("\x00 \n\r\t"))
    except Exception:
        return {}


def _scan(obj):
    me = obj.data
    if "BABFT_BlockType" not in me.attributes or not me.polygons:
        return None
    P = len(me.polygons)
    ls = np.empty(P, np.int32)
    me.polygons.foreach_get("loop_start", ls)
    lv = np.empty(len(me.loops), np.int32)
    me.loops.foreach_get("vertex_index", lv)
    fmn = np.minimum.reduceat(lv, ls)
    fmx = np.maximum.reduceat(lv, ls)
    layer = me.attributes["BABFT_BlockType"]
    first, vr, names = [], [], []
    f = 0
    while f < P:
        nm = layer.data[f].value.decode("utf-8", "ignore").strip("\x00")
        e = min(f + (5 if "Wedge" in nm else 6), P)
        first.append(f)
        names.append(nm)
        vr.append([int(fmn[f:e].min()), int(fmx[f:e].max())])
        f = e
    ext, ids = {}, {}
    for k, nm in enumerate(names):
        if nm == "Piston":
            m = _meta(me, first[k])
            ids[k] = m.get("I")
            try:
                ext[k] = float(m.get("M", {}).get("ExtendLength", 10.0))
            except (TypeError, ValueError, AttributeError):
                ext[k] = 10.0
    mw = np.array(obj.matrix_world)
    local = np.empty(len(me.vertices) * 3, np.float32)
    me.vertices.foreach_get("co", local)
    local = local.reshape(-1, 3).astype(np.float64)
    return {"obj": obj, "me": me, "first": first, "vr": vr, "names": names, "ext": ext, "ids": ids,
            "mw3": mw[:3, :3], "local": local, "co": local @ mw[:3, :3].T + mw[:3, 3]}


def solve(sc, log=print):
    gmap = []
    for oi, s in enumerate(sc):
        gmap += [(oi, k) for k in range(len(s["vr"]))]
    n = len(gmap)
    names = [sc[oi]["names"][k] for oi, k in gmap]

    def pts(g):
        oi, k = gmap[g]
        a, b = sc[oi]["vr"][k]
        return sc[oi]["co"][a:b + 1]

    lo, hi = np.empty((n, 3)), np.empty((n, 3))
    for g in range(n):
        seg = pts(g)
        lo[g], hi[g] = seg.min(axis=0), seg.max(axis=0)
    cen, axs, half = np.zeros((n, 3)), np.tile(np.eye(3), (n, 1, 1)), np.zeros((n, 3))
    for g in range(n):
        v = pts(g)
        e = np.stack([v[1] - v[0], v[3] - v[0], v[4] - v[0]])
        ln = np.linalg.norm(e, axis=1)
        if not np.all(np.isfinite(e)) or ln.min() < 1e-9:
            lo[g] = hi[g] = cen[g] = 1e12 + 100.0 * g        # битый блок ни с чем не связан
            continue
        cen[g], axs[g], half[g] = v[0] + e.sum(axis=0) / 2, e / ln[:, None], ln / 2
    is_p = np.array([nm == "Piston" for nm in names], bool)
    is_bar = np.array([nm in BARRIER for nm in names], bool)
    pistons = np.nonzero(is_p)[0].tolist()
    log(f"[BABFT] Поршни: блоков {n}, поршней {len(pistons)}; типы: {dict(Counter(names).most_common())}")
    if not pistons:
        return gmap, np.zeros((n, 3)), [], []

    def touching(c, a, h, idx, tol):
        b, t = axs[idx], cen[idx] - c
        ok = np.ones(len(idx), bool)
        test = [np.broadcast_to(a[i], (len(idx), 3)) for i in range(3)] + [b[:, j] for j in range(3)]
        test += [np.cross(a[i], b[:, j]) for i in range(3) for j in range(3)]
        for ax in test:
            ln = np.linalg.norm(ax, axis=1)
            ra = np.abs(ax @ a.T) @ h
            rb = (np.abs(np.einsum('nk,njk->nj', ax, b)) * half[idx]).sum(axis=1)
            ok &= (np.abs((t * ax).sum(axis=1)) <= ra + rb + tol * ln + 1e-9) | (ln < 1e-6)
        return idx[ok]

    def cells(l, h):
        i0 = np.floor((l - EPS) / CELL).astype(int)
        i1 = np.floor((h + EPS) / CELL).astype(int)
        for x in range(i0[0], i1[0] + 1):
            for y in range(i0[1], i1[1] + 1):
                for z in range(i0[2], i1[2] + 1):
                    yield (x, y, z)

    grid_r, grid_f = {}, {}
    for g in range(n):
        for c in cells(lo[g], hi[g]):
            grid_f.setdefault(c, []).append(g)
            if not is_bar[g] and not is_p[g]:
                grid_r.setdefault(c, []).append(g)
    adj_r, adj_f = {}, {}

    def neighbours(g, grid, cache):
        r = cache.get(g)
        if r is None:
            cand = set()
            for c in cells(lo[g], hi[g]):
                cand.update(grid.get(c, ()))
            cand.discard(g)
            if cand:
                idx = np.fromiter(cand, dtype=np.int64, count=len(cand))
                ok = np.all(lo[idx] - EPS <= hi[g], axis=1) & np.all(hi[idx] + EPS >= lo[g], axis=1)
                r = set(touching(cen[g], axs[g], half[g], idx[ok], EPS).tolist())
            else:
                r = set()
            cache[g] = r
        return r

    def flood(seeds):
        seen = set(seeds)
        q = deque(seeds)
        while q:
            g = q.popleft()
            for j in neighbours(g, grid_r, adj_r):
                if j not in seen:
                    seen.add(j)
                    q.append(j)
        return seen

    rotor = {}
    for m in range(n):
        if names[m] != "Motor":
            continue
        v = pts(m)
        if len(v) < 8:
            continue
        axes = [v[1] - v[0], v[0] - v[3], v[4] - v[0]]
        size = [float(np.linalg.norm(a)) for a in axes]
        if min(size) < 1e-6:
            continue
        ux, uz, uy = (a / l for a, l in zip(axes, size))
        c = v.mean(axis=0)
        reach = max(size) / 2 + ROTOR_GAP[1]
        near = np.nonzero(np.all(lo <= hi[m] + reach, axis=1) & np.all(hi >= lo[m] - reach, axis=1) & ~is_p)[0]
        for j in near.tolist():
            if j == m:
                continue
            d = pts(j) - c
            px, py, pz = d @ ux, d @ uy, d @ uz
            if (px.min() < size[0] / 2 - EPS and px.max() > -size[0] / 2 + EPS and
                    py.min() < size[2] / 2 - EPS and py.max() > -size[2] / 2 + EPS and
                    ROTOR_GAP[0] <= pz.min() - size[1] / 2 <= ROTOR_GAP[1]):
                rotor.setdefault(m, set()).add(j)
                rotor.setdefault(j, set()).add(m)

    spinning = {j for m, js in rotor.items() if names[m] == "Motor" for j in js}
    root_set, seen_all, best = set(), set(), (False, 0)
    for g in range(n):
        if g in seen_all or is_bar[g] or is_p[g]:
            continue
        c = flood([g])
        seen_all |= c
        rank = (not (c & spinning), len(c))
        if rank > best:
            root_set, best = c, rank

    def contacts(c, a, h, skip, tol=EPS):
        r = np.abs(a.T) @ h + tol
        idx = np.nonzero(np.all(lo <= c + r, axis=1) & np.all(hi >= c - r, axis=1))[0]
        return set(touching(c, a, h, idx, tol).tolist()) - {skip}

    def head_of(p):
        oi, k = gmap[p]
        top = cen[p] + axs[p][2] * (half[p][2] + sc[oi]["ext"].get(k, 10.0) + HEAD / 2)
        return contacts(top, axs[p], np.array([half[p][0], half[p][1], HEAD / 2]), p)

    heads = {p: head_of(p) - contacts(cen[p], axs[p], half[p], p) for p in pistons}
    plans, missed = [], []
    for gi, p in enumerate(pistons):
        oi, k = gmap[p]
        s = sc[oi]
        ls = 2 * half[p]
        if ls.min() <= 0:
            continue
        ext = s["ext"].get(k, 10.0)
        pid = s["ids"].get(k)
        tag = f"#{gi} (ID {pid}) ход {ext}; пластина {ls[0]:.2f}x{ls[1]:.2f}x{ls[2]:.2f}"
        uy = axs[p][2]
        base_seeds = contacts(cen[p], axs[p], half[p], p)
        head_seeds = set(heads[p])
        for q in pistons:
            if q != p and p in heads[q]:
                base_seeds |= heads[q] - {p}
        for gap in BASE_GAPS:
            if base_seeds:
                break
            base_seeds = contacts(cen[p], axs[p], half[p], p, gap) - head_seeds
        head_seeds -= base_seeds
        if not head_seeds:
            missed.append(f"{tag}; на расстоянии хода нет блоков - двигать нечего")
            continue
        base = flood(base_seeds) | {p}
        head = flood(head_seeds)
        if base & head:
            missed.append(f"{tag}; голова связана с основанием ({len(base & head)}бл)")
            continue
        b_root, h_root = bool(base & root_set), bool(head & root_set)
        if h_root and not b_root:
            base_moves = True
        elif b_root and not h_root:
            base_moves = False
        else:
            base_moves = len(base) < len(head)
        if base_moves:
            mover, anchor, direction, who = base, head, 1.0, "основание"
        else:
            mover, anchor, direction, who = head, base, -1.0, "головная часть"
        plans.append({"gi": gi, "p": p, "vec": direction * uy * ext, "mover": mover, "anchor": anchor,
                      "base": base, "head": head, "who": who, "ext": ext, "tag": tag})

    vmap = {}
    for qi, pl in enumerate(plans):
        for g in pl["base"] | pl["head"]:
            vmap.setdefault(g, []).append(qi)
    disp = np.zeros((n, 3))
    for pi in sorted(range(len(plans)), key=lambda i: (sc[gmap[plans[i]['p']][0]]['ids'].get(gmap[plans[i]['p']][1]) or 0)):
        pl = plans[pi]
        owner, q = {}, deque()
        for g in pl["anchor"]:
            owner[g] = 0
            q.append(g)
        if not (pl["mover"] & root_set):
            for g in root_set:
                if g not in owner:
                    owner[g] = 0
                    q.append(g)
        for g in pl["mover"]:
            if g not in owner:
                owner[g] = 1
                q.append(g)
        used = {pi}
        while q:
            g = q.popleft()
            o = owner[g]
            nb = set(neighbours(g, grid_f, adj_f)) | rotor.get(g, set())
            for qi in vmap.get(g, ()):
                if qi not in used:
                    used.add(qi)
                    nb |= plans[qi]["base"] | plans[qi]["head"]
            for j in nb:
                if j not in owner:
                    owner[j] = o
                    q.append(j)
        terr = [g for g, o in owner.items() if o == 1]
        pl["terr"] = terr
        disp[terr] += pl["vec"]
        s = sc[gmap[pl["p"]][0]]
        log(f"[BABFT] Поршень #{pl['gi']}: {pl['who']}, блоков {len(terr)} (жёстко {len(pl['mover'])}), "
            f"на {pl['ext']:.2f}; {pl['tag']}")

    empty = [pl for pl in plans if all(is_p[g] for g in pl["terr"])]
    for pl in empty:
        missed.append(f"{pl['tag']}; основание ни к чему не прикреплено - сдвинулась только пластина")
    plans = [pl for pl in plans if pl not in empty]
    log(f"[BABFT] Поршни: задвинуто {len(plans)} из {len(pistons)}; не найдено {len(missed)}")
    for m in missed:
        log(f"[BABFT]   не найдена: {m}")
    return gmap, disp, plans, missed


def retract_scene(objs, log=print):
    log(f"[BABFT] Поршни: объектов на входе {len(objs)}")
    sc = [s for s in (_scan(o) for o in objs if o.type == 'MESH') if s]
    if not sc:
        log("[BABFT] Поршни: у объектов нет атрибута BABFT_BlockType")
        return 0
    gmap, disp, plans, _missed = solve(sc, log)
    if not plans:
        return 0
    inv = [np.linalg.inv(s["mw3"]) for s in sc]
    dirty = set()
    for g in np.nonzero(np.any(np.abs(disp) > 1e-9, axis=1))[0].tolist():
        oi, k = gmap[g]
        a, b = sc[oi]["vr"][k]
        sc[oi]["local"][a:b + 1] += inv[oi] @ disp[g]
        dirty.add(oi)
    for oi in dirty:
        s = sc[oi]
        s["me"].vertices.foreach_set("co", s["local"].astype(np.float32).ravel())
        s["me"].update()
    for pl in plans:
        per = {}
        for g in pl["terr"]:
            oi, k = gmap[g]
            a, b = sc[oi]["vr"][k]
            per.setdefault(oi, []).extend(range(a, b + 1))
        for oi, idx in per.items():
            vg = sc[oi]["obj"].vertex_groups.new(name=f"PISTON_{pl['gi']}_moving")
            vg.add(idx, 1.0, 'REPLACE')
    return len(plans)
