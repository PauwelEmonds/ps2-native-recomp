#!/usr/bin/env python3
"""Takes apart the VIF1 words that PS2_VIF1_DUMP wrote (runtime/src/vif.cpp): the VIF codes, and for every VU1 program start
(MSCAL, MSCALF, MSCNT) the unpacks and other codes that came before it. For studying a game's VU1 packets.

  python scripts/vif1dump.py dump.bin                 a summary: VIF codes, program starts by address, the commonest packet shapes
  python scripts/vif1dump.py dump.bin --list 40       the first 40 program starts with their unpacks
  python scripts/vif1dump.py dump.bin --start 1c0 --list 5 --data
                                                    only the starts at 0x1C0, with the unpacked data (as floats and hex)

An unpack is shown as `UNPACK V4-32 n=12 addr=0x010 +TOPS`: format, element count, VU memory address in quadwords, and whether
the address counts from TOPS (the double buffer, FLG bit 15 of the code). Data words are given raw, as they came.
"""
import argparse
import collections
import struct
import sys

FORMATS = {0x0: 'S-32', 0x1: 'S-16', 0x2: 'S-8', 0x4: 'V2-32', 0x5: 'V2-16', 0x6: 'V2-8', 0x8: 'V3-32', 0x9: 'V3-16',
           0xA: 'V3-8', 0xC: 'V4-32', 0xD: 'V4-16', 0xE: 'V4-8', 0xF: 'V4-5'}
NAMES = {0x00: 'NOP', 0x01: 'STCYCL', 0x02: 'OFFSET', 0x03: 'BASE', 0x04: 'ITOP', 0x05: 'STMOD', 0x06: 'MSKPATH3', 0x07: 'MARK',
         0x10: 'FLUSHE', 0x11: 'FLUSH', 0x13: 'FLUSHA', 0x14: 'MSCAL', 0x15: 'MSCALF', 0x17: 'MSCNT', 0x20: 'STMASK', 0x30: 'STROW',
         0x31: 'STCOL', 0x4A: 'MPG', 0x50: 'DIRECT', 0x51: 'DIRECTHL'}


def element_bits(fmt):
    if fmt == 0xF:
        return 16
    return (32 >> (fmt & 3)) * ((fmt >> 2) + 1)


def parse(words):
    """Yields (frame, code, imm, num, cmd, data words) for every VIF code."""
    i, frame, cl, wl = 0, None, 1, 1
    while i < len(words):
        w = words[i]
        if w == 0x46524D45 and i + 1 < len(words):  # the frame mark of PS2_VIF1_DUMP
            frame = words[i + 1]
            i += 2
            continue
        imm, num, cmd = w & 0xFFFF, (w >> 16) & 0xFF, (w >> 24) & 0x7F
        i += 1
        n = 0
        if cmd == 0x01:
            cl, wl = imm & 0xFF, (imm >> 8) & 0xFF
        elif cmd == 0x20:
            n = 1
        elif cmd in (0x30, 0x31):
            n = 4
        elif cmd == 0x4A:
            n = (num or 256) * 2
        elif cmd in (0x50, 0x51):
            n = (imm or 65536) * 4
        elif cmd >= 0x60:
            fmt = cmd & 0xF
            count = num or 256
            if wl <= cl:
                elements = count
            else:
                elements = (count // wl) * cl + min(count % wl, cl)
            n = (elements * element_bits(fmt) + 31) // 32
        yield frame, cmd, imm, num, (cl, wl), words[i:i + n]
        i += n


def describe(cmd, imm, num, cycle):
    if cmd >= 0x60:
        fmt = cmd & 0xF
        flags = ('+TOPS' if imm & 0x8000 else '') + (' unsigned' if imm & 0x4000 else '') + (' masked' if cmd & 0x10 else '')
        return f'UNPACK {FORMATS.get(fmt, hex(fmt))} n={num or 256} addr=0x{imm & 0x3FF:03X} {flags}'.rstrip() + \
            (f' cycle cl={cycle[0]} wl={cycle[1]}' if cycle != (1, 1) else '')
    name = NAMES.get(cmd, f'code 0x{cmd:02X}')
    if cmd in (0x14, 0x15, 0x17):
        return f'{name} 0x{imm * 8:X}' if cmd != 0x17 else name
    if cmd == 0x01:
        return f'STCYCL cl={imm & 0xFF} wl={imm >> 8 & 0xFF}'
    if cmd in (0x02, 0x03, 0x04):
        return f'{name} {imm & 0x3FF}'
    if cmd in (0x50, 0x51):
        return f'{name} {imm or 65536} qwords'
    if cmd == 0x4A:
        return f'MPG {num or 256} instructions at 0x{imm * 8:X}'
    return name


def show_data(data, cmd):
    if cmd < 0x60 or (cmd & 0xF) not in (0x0, 0x4, 0x8, 0xC):  # floats only for the 32-bit formats
        for k in range(0, len(data), 8):
            print('        ' + ' '.join(f'{x:08X}' for x in data[k:k + 8]))
        return
    for k in range(0, len(data), 4):
        q = data[k:k + 4]
        f = struct.unpack(f'<{len(q)}f', struct.pack(f'<{len(q)}I', *q))
        print('        ' + ' '.join(f'{x:08X}' for x in q).ljust(36) + '  ' + ' '.join(f'{v:12.5g}' for v in f))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('dump')
    ap.add_argument('--list', type=int, default=0, help='show this many program starts with what came before them')
    ap.add_argument('--start', type=lambda v: int(v, 16), default=None, help='only program starts at this address (hex)')
    ap.add_argument('--data', action='store_true', help='with --list: the unpacked words too')
    a = ap.parse_args()
    raw = open(a.dump, 'rb').read()
    words = struct.unpack(f'<{len(raw) // 4}I', raw[:len(raw) // 4 * 4])
    codes = collections.Counter()
    starts = collections.Counter()
    shapes = collections.Counter()
    group = []
    shown = 0
    for frame, cmd, imm, num, cycle, data in parse(words):
        codes[NAMES.get(cmd, 'UNPACK' if cmd >= 0x60 else hex(cmd))] += 1
        if cmd in (0x14, 0x15, 0x17):
            start = imm * 8 if cmd != 0x17 else None
            starts[f'0x{start:X}' if start is not None else 'MSCNT'] += 1
            shape = ' | '.join(describe(c, i, n, cy) for c, i, n, cy, _ in group if c >= 0x60)
            shapes[(f'0x{start:X}' if start is not None else 'MSCNT', shape)] += 1
            if a.list and shown < a.list and (a.start is None or start == a.start):
                print(f'frame {frame}: {describe(cmd, imm, num, cycle)}')
                for c, i, n, cy, d in group:
                    print(f'    {describe(c, i, n, cy)}' + (f'  ({len(d)} words)' if d else ''))
                    if a.data and d:
                        show_data(d, c)
                shown += 1
            group = []
        else:
            group.append((cmd, imm, num, cycle, data))
    if a.list:
        return
    print('VIF codes:', ', '.join(f'{k} {v}' for k, v in codes.most_common()))
    print('program starts:', ', '.join(f'{k} {v}' for k, v in starts.most_common()))
    print('commonest packet shapes (the unpacks before a start):')
    for (start, shape), n in shapes.most_common(25):
        print(f'  {n:6} x {start}: {shape or "(no unpack)"}')


if __name__ == '__main__':
    sys.exit(main())
