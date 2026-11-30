#!/usr/bin/env python3
"""Draws one frame's VU1 packets (from PS2_VIF1_DUMP, walked by vu1packets.py) without VU1 or the GS: the world meshes of
routine 0x1E0 (rigid) and 0x210 (skinned: up to three weighted bones from the table of program 0x1170) transformed by the
matrix in vf16-19 (routines 0x3A0 and 0x340), as the VU1 microcode does, rasterised in submission order with the
GS's depth test (TEST and ZBUF from the packets' A+D writes) and the vertex colours (no textures yet). For checking that the
packet format is understood: with --frame the picture is laid next to the emulated frame, and a third panel draws the decoded
triangles as lines over the emulated frame.

  python scripts/vu1view.py dump.bin out.png [--frame emulated.ppm] [--xoff 1792 --yoff 1792] [--check trace.txt]

--check takes the stderr of a run with PS2_TRACE_DRAWS=<frame> PS2_TRACE_VERTS=0 PS2_ONE_THREAD=1 (and PS2_VIF1_DUMP of the same
frame) and counts, per routine and ITOP, how many decoded vertices the GS really got (within 2/16 pixel, raw 16-bit positions).

The microcode's matrix is built so that the float bits of X/W and Y/W are the GS's 12.4 fixed point screen position (all values
of a view fall in one binade, and its mantissa's low 16 bits are the position) and the float bits of Z/W are the GS's Z (larger
is nearer; the game tests GEQUAL). Here the positions are read back linearly from the float values, so vertices off the screen
do not wrap. Checked against the GS's own vertices (PS2_TRACE_DRAWS + PS2_TRACE_VERTS) on a level frame: every vertex of the
0x1E0 draws within 2/16 pixel, the Z values equal or one apart (the VU's rounding).
"""
import argparse
import struct
import sys

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, __import__('os').path.dirname(__file__))
import vu1packets as vp  # noqa: E402


def as_f32(words):
    return np.array(words, dtype=np.uint32).view(np.float32)


def stride_of(x):
    """The header's x as a float plus 1.0: the microcode's quadwords per vertex (in the low bits of the sum)."""
    return struct.unpack('<I', struct.pack('<f', struct.unpack('<f', struct.pack('<I', x))[0] + 1.0))[0] & 0xFFFF


def screen(v):
    """Float X/W (or Y/W) values of one mesh -> 12.4 fixed point screen positions, unwrapped (see the module comment)."""
    bits = v.view(np.uint32)
    mid = int(np.median(bits[np.isfinite(v) & (v > 0)])) if np.any(v > 0) else 0
    e = ((mid >> 23) & 0xFF) - 127
    k = (mid >> 16) & 0x7F
    return (v.astype(np.float64) * 2.0 ** (23 - e) - 2 ** 23 - k * 65536) / 16.0


# Routines that load quadwords of the packet into consecutive vector registers, from this register on (0x338 ... 0x460 in the
# microcode, one load an instruction with a check for the end every four): vf9-11 constants, vf12-15 a saved matrix, vf16-19 the
# transform, vf20-27 the lights.
LOADS = {0x338: 9, 0x340: 10, 0x348: 11, 0x368: 12, 0x370: 13, 0x378: 14, 0x380: 15, 0x3A0: 16, 0x3A8: 17, 0x3B0: 18,
         0x3B8: 19, 0x3D8: 20, 0x3E0: 21, 0x3E8: 22, 0x3F0: 23, 0x410: 24, 0x418: 25, 0x420: 26, 0x428: 27, 0x448: 28}


def itof(words, frac):
    return np.array(words, dtype=np.uint32).view(np.int32).astype(np.float32) / np.float32(1 << frac)


def collect(words):
    """Every mesh of the frame as {'out': VU1's transformed X, Y, Z, W per vertex, 'rgba', 'adc', 'prim', depth state}."""
    meshes = []
    vf = [np.zeros(4, np.float32) for _ in range(32)]
    state = {'test': 0, 'zbuf': 0}

    def mesh(at, vu, x, y, out, rgba, adc, routine):
        test = state['test']
        meshes.append({'out': out, 'rgba': np.array(rgba, dtype=np.float32), 'adc': adc, 'prim': (y >> 15) & 0x7FF,
                       'ztest': (test >> 17) & 3 if (test >> 16) & 1 else 1, 'zwrite': not (state['zbuf'] >> 32) & 1,
                       'routine': routine, 'itop': vu.itop})

    def on_packet(frame, routine, at, vu):
        if at is None:
            return
        x, y, z, w = vu.q(at)
        if routine in (0x1C0, 0x478):  # A+D register writes: data low, data high, register
            for k in range(x & 0x7FFF):
                lo, hi, reg, _ = vu.q(at + 1 + k)
                if reg & 0xFF == 0x47:
                    state['test'] = lo | hi << 32
                elif reg & 0xFF == 0x4E:
                    state['zbuf'] = lo | hi << 32
        elif routine in LOADS:
            for k in range(w):
                if LOADS[routine] + k < 32:
                    vf[LOADS[routine] + k] = as_f32(vu.q(at + 1 + k))
        elif routine == 0x260:  # depth bias on: the matrix is saved in vf12-15 (the bias itself is left out here)
            vf[12:16] = [v.copy() for v in vf[16:20]]
        elif routine == 0x270:  # and restored
            vf[16:20] = [v.copy() for v in vf[12:16]]
        elif routine in (0x1E0, 0x210):
            n, stride = x & 0x7FFF, stride_of(x)
            m = np.array(vf[16:20])
            rgba, adc, pos = [], [], []
            for i in range(n):
                base = at + 1 + i * stride
                if routine == 0x1E0:  # rigid: ST, RGBA, XYZ
                    rgba.append(vu.q(base + 1))
                    p = vu.q(base + 2)
                    q = itof(p[:3], 4)
                else:  # skinned: ST, weights, normal with the bone addresses in its low bits, RGBA, XYZ
                    weights = itof(vu.q(base + 1)[:3], 15)
                    bones = [v & 0xFFFF for v in vu.q(base + 2)[:3]]
                    rows = sum(weights[k] * np.array([as_f32(vu.q(bones[k] + r)) for r in range(3)]) for k in range(3))
                    rgba.append(vu.q(base + 3))
                    p = vu.q(base + 4)
                    local = itof(p[:3], 4)
                    q = (rows[0, :3] * local[0] + rows[1, :3] * local[1] + rows[2, :3] * local[2] + rows[:, 3]).astype(np.float32)
                adc.append(bool(p[3] & 0x8000))
                pos.append(q)
            pos = np.array(pos, dtype=np.float32)
            out = (m[3] + pos[:, 0:1] * m[0] + pos[:, 1:2] * m[1] + pos[:, 2:3] * m[2]).astype(np.float32)
            mesh(at, vu, x, y, out, rgba, adc, routine)

    vp.packets(words, on_packet)
    return meshes


def raster(meshes, width, height, xoff, yoff):
    img = np.zeros((height, width, 3), dtype=np.float32)
    depth = np.zeros((height, width), dtype=np.float64)  # the GS's Z: larger is nearer
    tris = 0
    lines = []
    for m in meshes:
        if m['routine'] == 0x210 and m['itop'] == 4:  # the skater drawn from the light into the shadow texture (FRAME 0x3E00)
            continue
        out = m['out']
        w = out[:, 3]
        with np.errstate(divide='ignore', invalid='ignore'):
            sx = screen((out[:, 0] / w).astype(np.float32)) - xoff
            sy = screen((out[:, 1] / w).astype(np.float32)) - yoff
            gz = (out[:, 2] / w).astype(np.float32).view(np.uint32).astype(np.float64)
        col = np.clip(m['rgba'][:, :3] / 128.0, 0, 1)
        kind = m['prim'] & 7
        for i in range(2, len(out)):
            if m['adc'][i]:
                continue
            a, b, c = (i - 2, i - 1, i) if kind == 4 else (0, i - 1, i) if kind == 5 else (None, None, None)
            if a is None or min(w[a], w[b], w[c]) <= 0:
                continue
            xs, ys = np.array([sx[a], sx[b], sx[c]]), np.array([sy[a], sy[b], sy[c]])
            x0, x1 = max(int(np.floor(xs.min())), 0), min(int(np.ceil(xs.max())), width - 1)
            y0, y1 = max(int(np.floor(ys.min())), 0), min(int(np.ceil(ys.max())), height - 1)
            if x0 > x1 or y0 > y1:
                continue
            area = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (xs[2] - xs[0]) * (ys[1] - ys[0])
            if abs(area) < 1e-6:
                continue
            gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
            l0 = ((xs[1] - gx) * (ys[2] - gy) - (xs[2] - gx) * (ys[1] - gy)) / area
            l1 = ((xs[2] - gx) * (ys[0] - gy) - (xs[0] - gx) * (ys[2] - gy)) / area
            l2 = 1 - l0 - l1
            inside = (l0 >= 0) & (l1 >= 0) & (l2 >= 0)
            if not inside.any():
                continue
            lines.append(((sx[a], sy[a]), (sx[b], sy[b]), (sx[c], sy[c])))
            z = l0 * gz[a] + l1 * gz[b] + l2 * gz[c]
            region = depth[y0:y1 + 1, x0:x1 + 1]
            test = m['ztest']
            win = inside & (False if test == 0 else True if test == 1 else (z >= region) if test == 2 else (z > region))
            if m['zwrite']:
                region[win] = z[win]
            pix = img[y0:y1 + 1, x0:x1 + 1]
            for ch in range(3):
                pix[..., ch][win] = (l0 * col[a, ch] + l1 * col[b, ch] + l2 * col[c, ch])[win]
            tris += 1
    return img, tris, lines


def check(meshes, trace, xoff, yoff):
    import collections
    import re
    gs = set()
    for line in open(trace, errors='replace'):
        m = re.match(r'\[gs-vert\] f\d+ #\d+ (.*)', line)
        if m:
            for part in m[1].split('|')[1:]:
                f = part.split()
                gs.add((round(float(f[0]) * 16), round(float(f[1]) * 16)))
    stat = collections.defaultdict(lambda: [0, 0, 0])
    for m in meshes:
        with np.errstate(all='ignore'):
            q = (np.float32(1) / m['out'][:, 3]).astype(np.float32)
            b = (m['out'][:, :3] * q[:, None]).astype(np.float32).view(np.uint32)
        hit = 0
        for i in range(len(b)):
            k = (int(b[i, 0] & 0xFFFF) - int(xoff * 16), int(b[i, 1] & 0xFFFF) - int(yoff * 16))
            hit += any((k[0] + dx, k[1] + dy) in gs for dx in range(-2, 3) for dy in range(-2, 3))
        s = stat[(m['routine'], m['itop'])]
        s[0] += 1
        s[1] += hit
        s[2] += len(b)
    for (routine, itop), (n, hit, total) in sorted(stat.items()):
        print(f'routine 0x{routine:X} ITOP {itop}: {n} meshes, {hit} of {total} vertices found in the GS trace ({100 * hit / total:.0f}%)')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('dump')
    ap.add_argument('out')
    ap.add_argument('--frame', help='the emulated frame (PPM/PNG) to put next to it')
    ap.add_argument('--xoff', type=float, default=1792)
    ap.add_argument('--yoff', type=float, default=1792)
    ap.add_argument('--width', type=int, default=512)
    ap.add_argument('--height', type=int, default=512)
    ap.add_argument('--check', help='a PS2_TRACE_DRAWS + PS2_TRACE_VERTS log of the same frame to compare the vertices with')
    a = ap.parse_args()
    raw = open(a.dump, 'rb').read()
    words = struct.unpack(f'<{len(raw) // 4}I', raw[:len(raw) // 4 * 4])
    meshes = collect(words)
    if a.check:
        check(meshes, a.check, a.xoff, a.yoff)
    img, tris, lines = raster(meshes, a.width, a.height, a.xoff, a.yoff)
    print(f'{len(meshes)} meshes, {tris} triangles drawn')
    pic = Image.fromarray((img * 255).astype(np.uint8))
    if a.frame:
        ref = Image.open(a.frame).convert('RGB')
        wire = ref.copy()
        draw = ImageDraw.Draw(wire)
        for t in lines:
            draw.line([t[0], t[1], t[2], t[0]], fill=(255, 0, 255), width=1)
        both = Image.new('RGB', (pic.width + ref.width * 2, max(pic.height, ref.height)))
        both.paste(pic, (0, 0))
        both.paste(ref, (pic.width, 0))
        both.paste(wire, (pic.width + ref.width, 0))
        pic = both
    pic.save(a.out)


if __name__ == '__main__':
    sys.exit(main())
