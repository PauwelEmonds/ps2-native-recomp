#!/usr/bin/env python3
"""Replays the VIF1 words that PS2_VIF1_DUMP wrote into a model of VU1 data memory and walks THPS4's VU1 command chain, so the
packets the game sends to VU1 can be read as what they are (matrices, materials, meshes) rather than as VIF codes.

THPS4's VU1 microcode is driven by a chain of packets in VU memory (see NATIVE_RENDERER.md): program 0x280 sets the read
pointer vi2 to TOP, 0x2C8 does that and runs the chain, 0x2D0 (and 0x40, which jumps there) runs the chain from vi2. Each packet
starts with a header quadword that is also a GIF tag (NLOOP, EOP, PRE, PRIM, FLG, NREG in x and y, REGS in z): the routine is
y × 8 (masked to 14 bits; y's low bits are unused by the GS), w = the number of quadwords after the header. When a header with
EOP is done VU1 kicks the whole chain to the GS, from the first header of the run; the routines transform their data in place.
Routine 0x290 sets vi2 = TOP + z and ends the run; 0x260 (depth bias on: saves the matrix and adds w × 2^-32 times its
W column to its Z column) and 0x270 (restores the matrix) take no quadwords after the header.

  python scripts/vu1packets.py dump.bin                summary: packets by routine
  python scripts/vu1packets.py dump.bin --list 50     the first 50 packets, one line each
"""
import argparse
import collections
import struct
import sys

sys.path.insert(0, __import__('os').path.dirname(__file__))
import vif1dump  # noqa: E402

QWORDS = 1024


def f32(u):
    return struct.unpack('<f', struct.pack('<I', u & 0xFFFFFFFF))[0]


class Vu1:
    """VU1 data memory as the VIF fills it (the same rules as runtime/src/vif.cpp)."""

    def __init__(self):
        self.mem = [[0, 0, 0, 0] for _ in range(QWORDS)]
        self.base = self.ofst = self.tops = self.top = 0
        self.itops = self.itop = 0
        self.dbf = False
        self.cl = self.wl = 1
        self.mode = 0
        self.mask = 0
        self.row = [0, 0, 0, 0]
        self.col = [0, 0, 0, 0]

    def code(self, cmd, imm, num, data):
        if cmd == 0x01:
            self.cl, self.wl = imm & 0xFF, (imm >> 8) & 0xFF
        elif cmd == 0x02:
            self.ofst, self.dbf, self.tops = imm & 0x3FF, False, self.base
        elif cmd == 0x03:
            self.base = imm & 0x3FF
        elif cmd == 0x04:
            self.itops = imm & 0x3FF
        elif cmd == 0x05:
            self.mode = imm & 3
        elif cmd == 0x20:
            self.mask = data[0]
        elif cmd == 0x30:
            self.row = list(data[:4])
        elif cmd == 0x31:
            self.col = list(data[:4])
        elif cmd in (0x14, 0x15, 0x17):
            self.top = self.tops
            self.itop = self.itops
            self.dbf = not self.dbf
            self.tops = self.base + (self.ofst if self.dbf else 0)
        elif cmd >= 0x60:
            self.unpack(cmd, imm, num, data)

    def unpack(self, cmd, imm, num, data):
        vn, vl = (cmd >> 2) & 3, cmd & 3
        masked = bool(cmd & 0x10)
        usn = bool(imm & 0x4000)
        num = num or 256
        addr = (imm & 0x3FF) + (self.tops if imm & 0x8000 else 0)
        wl = self.wl or 256
        cl = self.cl or 256
        comps = vn + 1
        bits = (32 >> vl) if not (vn == 3 and vl == 3) else 16
        pos = 0

        def element():
            nonlocal pos
            word, shift = pos // 32, pos % 32
            raw = (data[word] >> shift) if word < len(data) else 0
            if bits < 32:
                raw &= (1 << bits) - 1
            pos += bits
            if bits == 16 and not usn and raw & 0x8000:
                raw |= 0xFFFF0000
            if bits == 8 and not usn and raw & 0x80:
                raw |= 0xFFFFFF00
            return raw

        cycle = 0
        for _ in range(num):
            fill = wl > cl and cycle >= cl
            value = [0, 0, 0, 0]
            if not fill:
                if vn == 3 and vl == 3:
                    c = element()
                    value = [(c & 0x1F) << 3, ((c >> 5) & 0x1F) << 3, ((c >> 10) & 0x1F) << 3, ((c >> 15) & 1) << 7]
                else:
                    for j in range(comps):
                        value[j] = element()
                    if comps == 1:
                        value = [value[0]] * 4
                    elif comps == 2:
                        value = [value[0], value[1], value[0], value[1]]
            q = self.mem[addr % QWORDS]
            mrow = min(cycle, 3)
            for j in range(4):
                m = (self.mask >> ((mrow * 4 + j) * 2)) & 3 if masked else 0
                if m == 3:
                    continue
                if m == 1:
                    out = self.row[j]
                elif m == 2:
                    out = self.col[mrow]
                elif self.mode == 1:
                    out = value[j] + self.row[j]
                elif self.mode == 2:
                    out = value[j] + self.row[j]
                    self.row[j] = out & 0xFFFFFFFF
                elif self.mode == 3:
                    out = value[j]
                    self.row[j] = out
                else:
                    out = value[j]
                q[j] = out & 0xFFFFFFFF
            cycle += 1
            if cycle < wl:
                addr += 1
            else:
                addr += 1 + (cl - wl if cl > wl else 0)
                cycle = 0

    def q(self, a):
        return self.mem[a % QWORDS]


def packets(words, on_packet):
    """Calls on_packet(frame, routine, header address, Vu1) for every packet VU1 reads (header address None for a program
    start outside the chain)."""
    vu = Vu1()
    vi2 = 0
    for frame, cmd, imm, num, cycle, data in vif1dump.parse(words):
        vu.code(cmd, imm, num, data)
        if cmd not in (0x14, 0x15):
            continue
        start = imm * 8
        if start == 0x1170:  # the bone table (4 quadwords a bone, up to ITOP): each bone's translation goes into its rows' w
            for b in range(0, vu.itop, 4):
                t = vu.q(b + 3)
                for k in range(3):
                    vu.q(b + k)[3] = t[k]
        if start == 0x280:
            vi2 = vu.top
            continue
        if start == 0x2C8:
            vi2 = vu.top
        elif start not in (0x2D0, 0x40):
            on_packet(frame, start, None, vu)
            continue
        for _ in range(1024):
            x, y, z, w = vu.q(vi2)
            routine = (y * 8) & 0x3FFF
            if routine == 0x290:  # back to TOP + z, the end of this run (a ring buffer's wrap)
                vi2 = vu.top + z
                break
            on_packet(frame, routine, vi2, vu)
            vi2 += 1 if routine in (0x260, 0x270) else 1 + w  # these two use w as a value, not a length
            if x & 0x8000:  # EOP of the GIF tag that the header also is: VU1 kicks the chain and stops
                break


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('dump')
    ap.add_argument('--list', type=int, default=0, help='show this many packets')
    ap.add_argument('--routine', type=lambda v: int(v, 16), default=None, help='only packets for this routine (hex)')
    ap.add_argument('--data', action='store_true', help='with --list: the quadwords after the header (hex and float)')
    ap.add_argument('--max', type=int, default=24, help='with --data: at most this many quadwords a packet')
    a = ap.parse_args()
    raw = open(a.dump, 'rb').read()
    words = struct.unpack(f'<{len(raw) // 4}I', raw[:len(raw) // 4 * 4])
    count = collections.Counter()
    shown = [0]

    def on_packet(frame, routine, at, vu):
        count[f'0x{routine:X}'] += 1
        if at is not None and shown[0] < a.list and (a.routine is None or routine == a.routine):
            x, y, z, w = vu.q(at)
            print(f'{at:03X}: routine 0x{routine:X} x={x:08X} y={y:08X} z={z:08X} w={w}')
            if a.data:
                for k in range(1, min(w, a.max) + 1):
                    q = vu.q(at + k)
                    print('      ' + ' '.join(f'{v:08X}' for v in q) + '   ' + ' '.join(f'{f32(v):11.4g}' for v in q))
            shown[0] += 1

    packets(words, on_packet)
    if not a.list:
        print(', '.join(f'{k} {v}' for k, v in count.most_common()))


if __name__ == '__main__':
    sys.exit(main())
