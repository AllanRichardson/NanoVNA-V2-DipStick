#!/usr/bin/env python3
"""Run the DipStick UI of a V2_2 DT image in Unicorn and save its screens as PNGs.

Executes the real firmware code: the startup .data copy, the C++ constructors,
then dt_ui_start(), dt_ui_draw() and the input path (dt_host_push_event +
dt_host_input) with scripted jog/touch events. Only hardware-facing functions
are replaced: lcd_bulk (captured into a framebuffer), ili9341_set_madctl
(recorded), flash saves, sweep/calibration waits, delay, touch reads.

Usage: emu_dt.py binary.bin binary.elf outdir [script]
script: comma list of steps: R L C LONG (jog right/left/click/long press),
        CAL (a calibration for 1.5-31 MHz), SWEEP (a sweep finished: a dip at 14.2 MHz),
        STALE (an old range's sweep), FLAG (print dt_sweep_fresh),
        T:x:y (touch, landscape x,y), P:x:y (touch, portrait x,y), SHOT:name
"""
import os, struct, subprocess, sys
from unicorn import *
from unicorn.arm_const import *
from PIL import Image

img_path, elf, outdir = sys.argv[1:4]
script = sys.argv[4] if len(sys.argv) > 4 else "SHOT:start,R,SHOT:r1,C,SHOT:c1,LONG,SHOT:back"
os.makedirs(outdir, exist_ok=True)

syms = {}
for line in subprocess.run(['arm-none-eabi-nm', '-C', elf], capture_output=True, text=True).stdout.splitlines():
    p = line.split(' ', 2)
    if len(p) == 3:
        name = p[2].split('(')[0] if '(' in p[2] and not p[2].startswith('(') else p[2]
        syms.setdefault(name, int(p[0], 16))
        syms.setdefault(p[2], int(p[0], 16))
def S(n): return syms[n]

FLASH, APP, RAM = 0x08000000, 0x08004000, 0x20000000
RET = 0x08000100                      # return trap (bootloader area, never executed)
code = open(img_path, 'rb').read()
uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
uc.mem_map(FLASH, 256 * 1024)
uc.mem_write(FLASH, b'\xff' * 256 * 1024)          # erased flash: no saved slots or config
uc.mem_map(RAM, 64 * 1024)
uc.mem_map(0x40000000, 0x30000)
uc.mem_map(0xE0000000, 0x100000)
uc.mem_write(APP, code)
# startup: .data copy (bss is already zero)
d0, d1, la = S('_data'), S('_edata'), S('_data_loadaddr')
uc.mem_write(d0, bytes(uc.mem_read(la, d1 - d0)))

state = {'madctl': [], 'touch': None, 'bulks': 0, 'steps': 0}
fb = Image.new('RGB', (480, 480), (255, 0, 255))
extent = [0, 0]

def ret(uc, val=None):
    if val is not None: uc.reg_write(UC_ARM_REG_R0, val & 0xffffffff)
    uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

def h_lcd_bulk(uc, addr, size, _):
    x, y, w, h = [uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
    x, y = (x ^ 0x80000000) - 0x80000000 if x & 0x80000000 else x, y
    assert 0 < w * h <= 2048, (x, y, w, h)
    raw = bytes(uc.mem_read(S('ili9341_spi_buffers'), w * h * 2))
    for i in range(w * h):
        v = (raw[2 * i] << 8) | raw[2 * i + 1]          # buffer is byte-swapped RGB565
        px, py = x + i % w, y + i // w
        if 0 <= px < 480 and 0 <= py < 480:
            fb.putpixel((px, py), (((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31))
    extent[0] = max(extent[0], x + w); extent[1] = max(extent[1], y + h)
    state['bulks'] += 1
    ret(uc)

def h_madctl(uc, addr, size, _):
    state['madctl'].append(uc.reg_read(UC_ARM_REG_R0) & 0xff); ret(uc)

def h_touch(uc, addr, size, _):
    t = state['touch']
    if t is None: ret(uc, 0); return
    rx, ry = t
    uc.mem_write(uc.reg_read(UC_ARM_REG_R0), struct.pack('<H', rx))
    uc.mem_write(uc.reg_read(UC_ARM_REG_R1), struct.pack('<H', ry))
    state['touch'] = None                                  # one read while held, then lifted
    ret(uc, 1)

def h_ili_bulk(uc, addr, size, _):
    # the V2 driver's own path (text drawn by the host, e.g. the firmware-update screen):
    # same as lcd_bulk, but the pixels are wherever ili9341_spi_buffer points
    x, y, w, h = [uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
    assert 0 < w * h <= 2048, (x, y, w, h)
    buf = struct.unpack('<I', bytes(uc.mem_read(S('ili9341_spi_buffer'), 4)))[0]
    raw = bytes(uc.mem_read(buf, w * h * 2))
    for i in range(w * h):
        v = (raw[2 * i] << 8) | raw[2 * i + 1]
        px, py = x + i % w, y + i // w
        if 0 <= px < 480 and 0 <= py < 480:
            fb.putpixel((px, py), (((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31))
    state['bulks'] += 1
    ret(uc)

def h_ili_fill(uc, addr, size, _):
    x, y, w, h = [uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
    c = struct.unpack('<I', bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_SP), 4)))[0] & 0xffff
    v = ((c & 0xff) << 8) | (c >> 8)                       # RGB565() colours are byte-swapped
    rgb = (((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31)
    fb.paste(rgb, (max(x, 0), max(y, 0), min(x + w, 480), min(y + h, 480)))
    ret(uc)

hooks = {
    'lcd_bulk': h_lcd_bulk,
    'ili9341_bulk': h_ili_bulk,
    'ili9341_fill': h_ili_fill,
    'ili9341_set_madctl': h_madctl,
    'UIHW::touchPosition': h_touch,
}
# What is swept: DipStick's range changes are recorded in current_props and vnaMeasurement (as the V2 does),
# so SWEEP can fill measured[] for the range on screen. Offsets: properties_t and VNAMeasurement (gdb on the ELF).
P_F0, P_F1, P_PTS, P_STAT = 0x08, 0x10, 0x18, 0x1a
V_START, V_STEP, V_PTS = 0xc0, 0xc8, 0xd0
def props_range():
    cp = S('current_props')
    f0, f1 = struct.unpack('<qq', uc.mem_read(cp + P_F0, 16)); n = struct.unpack('<h', uc.mem_read(cp + P_PTS, 2))[0]
    return f0, f1, n
def set_range(f0=None, f1=None, n=None):
    cp = S('current_props'); o0, o1, on = props_range()
    f0 = o0 if f0 is None else f0; f1 = o1 if f1 is None else f1; n = on if n is None else n
    uc.mem_write(cp + P_F0, struct.pack('<qqh', f0, f1, n))
    if 'vnaMeasurement' in syms:
        vm = S('vnaMeasurement'); step = (f1 - f0) // (n - 1) if n > 1 else 0
        uc.mem_write(vm + V_START, struct.pack('<qqi', f0, step, n))
def h_set_freq(uc, a, s, _):            # UIActions::set_sweep_frequency(SweepParameter r0, freqHz_t r2:r3)
    t = uc.reg_read(UC_ARM_REG_R0); f = uc.reg_read(UC_ARM_REG_R2) | (uc.reg_read(UC_ARM_REG_R3) << 32)
    if t == 0: set_range(f0=f)
    elif t == 1: set_range(f1=f)
    ret(uc, 0)
def h_set_points(uc, a, s, _):
    set_range(n=uc.reg_read(UC_ARM_REG_R0)); ret(uc, 0)
for n, fn in (('UIActions::set_sweep_frequency', h_set_freq), ('UIActions::set_sweep_points', h_set_points)):
    if n in syms: hooks[n] = fn
for n in ['config_save', 'UIActions::config_save', 'UIActions::caldata_save', 'UIActions::set_sweep_frequency',
          'UIActions::set_sweep_points', 'dt_host_sweep_blocking', 'dt_host_collect_blocking', 'delay',
          'UIActions::enterBootload']:
    if n in syms and n not in hooks: hooks[n] = lambda uc, a, s, _: ret(uc, 0)
    else: print('no symbol', n)
for n, fn in hooks.items():
    a = S(n) & ~1
    uc.hook_add(UC_HOOK_CODE, fn, begin=a, end=a)
# ili9341_spi_wait_bulk is a small_function the board code binds at init (not run here):
# bind it (on entry to ui_enter_dfu, the only caller here) to a 'bx lr' stub in RAM above the real 48 KB (object -> vtable -> call)
STUB = RAM + 0xF000
uc.mem_write(STUB, struct.pack('<H', 0x4770))                       # bx lr
uc.mem_write(STUB + 0x10, struct.pack('<I', STUB | 1))              # vtable[0] = call()
def h_bind_wait(uc, addr, size, _):                                  # after the constructors reset it
    uc.mem_write(S('ili9341_spi_wait_bulk'), struct.pack('<I', STUB + 0x10))
uc.hook_add(UC_HOOK_CODE, h_bind_wait, begin=S('ui_enter_dfu') & ~1, end=S('ui_enter_dfu') & ~1)

def on_bad(uc, access, addr, size, value, _):
    print(f'BAD MEMORY access={access} addr={addr:#x} pc={uc.reg_read(UC_ARM_REG_PC):#x} lr={uc.reg_read(UC_ARM_REG_LR):#x} r0={uc.reg_read(UC_ARM_REG_R0):#x}')
    return False
uc.hook_add(UC_HOOK_MEM_INVALID, on_bad)

def call(fn, *args, limit=60_000_000):
    a = fn if isinstance(fn, int) else S(fn)
    regs = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
    for r, v in zip(regs, args): uc.reg_write(r, v & 0xffffffff)
    uc.reg_write(UC_ARM_REG_SP, 0x2000BF00)
    uc.reg_write(UC_ARM_REG_LR, RET | 1)
    uc.emu_start(a | 1, RET, count=limit)
    pc = uc.reg_read(UC_ARM_REG_PC)
    if pc != RET:
        raise SystemExit(f'{fn}: did not return (pc={pc:#x}): stuck or ran past the step limit')
    return uc.reg_read(UC_ARM_REG_R0)

# C++ constructors, as the reset handler runs them
ia, ie = S('__init_array_start'), S('__init_array_end')
for p in range(ia, ie, 4):
    f = struct.unpack('<I', uc.mem_read(p, 4))[0]
    if f not in (0, 0xffffffff): call(f & ~1)

def shot(name):
    w, h = extent if extent[0] else (480, 480)
    fb.crop((0, 0, w, h)).save(os.path.join(outdir, name + '.png'))
    print(f'{name}: {w}x{h}  madctl={[hex(m) for m in state["madctl"]]}  strips={state["bulks"]}')

EV = {'R': (3, 1), 'L': (2, 1), 'C': (4, 3), 'LONG': (4, 5)}
def event(btn, typ):
    call(S('dt_host_push_event(UIHW::UIEvent)'), btn | (typ << 8))
    call('dt_host_input')

def raw_for(lx, ly):                    # inverse of read_touch, with the defaults (FLIP on)
    cal = struct.unpack('<4h', uc.mem_read(S('config') + 20, 8))   # config_t.touch_cal
    px, py = 480 - lx, 320 - ly                                      # build default: FLIP on
    return int(px * cal[2] / 16 + cal[0]), int(py * cal[3] / 16 + cal[1])

call('dt_ui_start')
for step in script.split(','):
    if step.startswith('SHOT:'): shot(step[5:])
    elif step == 'CAL':                                    # a saved HF ALL calibration (1.5-31 MHz, 201 points) in use
        set_range(1_500_000, 31_000_000, 201)
        cp = S('current_props'); st = struct.unpack('<H', uc.mem_read(cp + P_STAT, 2))[0]
        uc.mem_write(cp + P_STAT, struct.pack('<H', st | 0x100))   # CALSTAT_APPLY
        # ... and saved in slot 0, which is what DipStick's band list checks (flash.hpp: slots from 0x08031000)
        size, csum_at, slot0 = 11424, 0x2c98, 0x08031000          # sizeof(properties_t), &checksum (gdb)
        b = bytearray(uc.mem_read(cp, size)); b[0:4] = struct.pack('<I', 0x8008123c)   # CONFIG_MAGIC
        v = 0
        for (w,) in struct.iter_unpack('<I', bytes(b[:size - 8])): v = ((((v << 1) | (v >> 31)) & 0xffffffff) + w) & 0xffffffff
        b[csum_at:csum_at + 4] = struct.pack('<I', v)
        uc.mem_write(slot0, bytes(b)); uc.mem_write(cp, bytes(b))
        call('dt_host_init()')
    elif step == 'SWEEP':                                  # a sweep of what is swept now finished (the main loop)
        f0, f1, n = props_range(); m = S('measured')
        for i in range(max(n, 0)):                       # an antenna: 50 ohm at 14.2 MHz, X = 300 (f/f0 - f0/f)
            f = f0 + (f1 - f0) * i / max(n - 1, 1); x = 300 * (f / 14.2e6 - 14.2e6 / f)
            g = complex(0, x) / complex(100, x)
            uc.mem_write(m + 8 * i, struct.pack('<ff', g.real, g.imag))
        if 'dt_sweep_fresh' in syms: uc.mem_write(S('dt_sweep_fresh'), b'\x01')   # DT-1.17 and later
        call('dt_ui_draw', 1)
    elif step == 'STALE': call('dt_ui_draw', 1)            # a 'sweep' left over from the previous range
    elif step == 'FLAG': print('dt_sweep_fresh =', uc.mem_read(S('dt_sweep_fresh'), 1)[0] if 'dt_sweep_fresh' in syms else 'none')
    elif step.startswith(('T:', 'P:')):
        k, x, y = step.split(':')
        x, y = int(x), int(y)
        if k == 'P':                                       # portrait -> landscape, as dt_touch_to_portrait inverts it
            alt = state['madctl'] and state['madctl'][-1] & 0x40   # MX: DipStick's alternative portrait
            x, y = (479 - y, x) if alt else (y, 319 - x)
        state['touch'] = raw_for(x, y)                     # landscape coordinates, as the panel reports
        call(S('dt_host_push_event(UIHW::UIEvent)'), 1 | (1 << 8))
        call('dt_host_input')
    else:
        event(*EV[step])
print('ok')
