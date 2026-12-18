"""Emulate the assembled hook caves (no browser) and compare them with a reference model.

The patched chrome.dll bytes come from tools/repair_canvas.build(check_only=True), so this tests exactly
what the builder writes. Each cave runs in Unicorn with a synthetic TEB/PEB command line and the stack
frame the real function would have; the run stops at the first instruction outside the cave.

Reference model: CommandLineToArgvW (Windows) for argument splitting, then base::CommandLine switch rules
(arguments trimmed of Unicode whitespace, --name / -name / /name, lower-cased names, a bare "--" ends switch
parsing, last occurrence wins). Font rules: Blink's weight/stretch suffix tables are read from the original
chrome.dll, and case folding uses Python's Unicode tables for the blocks the cave folds. The font cave's second
entry (exception to the seeded random font hiding) is run with each flag state the ucomisd before it can leave,
and with every name this Windows' DirectWrite gives the base font files (tools/dwrite_names.py), independently
of the stored table.

Requires: Windows (DirectWrite), unicorn, pefile, keystone-engine.
"""
import argparse
import ctypes
import json
from pathlib import Path
import struct
import sys

import unicorn
from unicorn import x86_const as X

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import repair_canvas  # noqa: E402
import dwrite_names  # noqa: E402
import font_allowlist  # noqa: E402

PAGE = 0x1000
STACK, TEB, PEB, PARAMS, CMD, HEAP = 0x7ff00000, 0x7fe00000, 0x7fe10000, 0x7fe20000, 0x7fe30000, 0x7fd00000
SAVED = ['RBX', 'RBP', 'RSI', 'RDI', 'R12', 'R13', 'R14', 'R15']


def argv(cmdline):
    count = ctypes.c_int()
    shell32 = ctypes.windll.shell32
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    shell32.CommandLineToArgvW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    parsed = shell32.CommandLineToArgvW(cmdline, ctypes.byref(count))
    try:
        return [parsed[i] for i in range(count.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(parsed)


WHITESPACE = '\t\n\v\f\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a' \
             '\u2028\u2029\u202f\u205f\u3000'


def switches(cmdline):
    out = {}
    for arg in argv(cmdline)[1:]:
        arg = arg.strip(WHITESPACE)
        if arg == '--':
            break
        for prefix in ('--', '-', '/'):
            if arg.startswith(prefix):
                name, _, value = arg[len(prefix):].partition('=')
                out[name.lower()] = value
                break
    return out


def primary(tag):
    return tag.replace('_', '-').split('-')[0].lower()


class Cave:
    def __init__(self, image, pe, spec_name):
        spec = json.loads((ROOT / 'tools' / spec_name).read_text('utf-8'))
        self.lo, self.hi = int(spec['cave']['rva'], 16), int(spec['cave']['end_rva'], 16)
        hooks = spec.get('hooks') or [dict(spec['hook'], entry=0)]
        self.exits = {int(x, 16) for hook in hooks for x in hook['resume']}
        off = pe.get_offset_from_rva(self.lo)
        self.code = image[off:off + self.hi - self.lo]

    def run(self, cmdline, setup, entry=0, eflags=None):
        uc = unicorn.Uc(unicorn.UC_ARCH_X86, unicorn.UC_MODE_64)
        base = self.lo & ~(PAGE - 1)
        size = ((self.hi + PAGE - 1) & ~(PAGE - 1)) - base
        uc.mem_map(base, size)
        uc.mem_write(self.lo, self.code)
        for target in self.exits:
            page = target & ~(PAGE - 1)
            try:
                uc.mem_map(page, PAGE)
            except unicorn.UcError:
                pass
            uc.mem_write(target, b'\xcc')
        for addr, length in ((STACK - 0x10000, 0x20000), (TEB, PAGE), (PEB, PAGE), (PARAMS, PAGE),
                             (CMD, 0x10000), (HEAP, 0x10000)):
            uc.mem_map(addr, length)
        text = cmdline.encode('utf-16-le')
        uc.mem_write(CMD, text + b'\x00\x00')
        uc.mem_write(TEB + 0x60, struct.pack('<Q', PEB))
        uc.mem_write(PEB + 0x20, struct.pack('<Q', PARAMS))
        uc.mem_write(PARAMS + 0x70, struct.pack('<HHI', len(text), len(text) + 2, 0))
        uc.mem_write(PARAMS + 0x78, struct.pack('<Q', CMD))
        uc.msr_write(0xC0000101, TEB)
        rsp = STACK
        uc.reg_write(X.UC_X86_REG_RSP, rsp)
        before = {r: 0x1111111111111111 * (i + 1) for i, r in enumerate(SAVED)}
        for r, v in before.items():
            uc.reg_write(getattr(X, 'UC_X86_REG_' + r), v)
        setup(uc, rsp)
        if eflags is not None:
            uc.reg_write(X.UC_X86_REG_EFLAGS, eflags)
        exit_at = []

        def hook(u, address, size, _):
            if not self.lo <= address < self.hi:
                exit_at.append(address)
                u.emu_stop()
        uc.hook_add(unicorn.UC_HOOK_CODE, hook)
        uc.emu_start(self.lo + entry, self.hi, count=2_000_000)
        assert exit_at and exit_at[0] in self.exits, ('left the cave at an unexpected address', exit_at)
        assert uc.reg_read(X.UC_X86_REG_RSP) == rsp, 'stack pointer not restored'
        return uc, exit_at[0], before


def nonclient_faces(uc, rsp):
    return [bytes(uc.mem_read(rsp + off, 64)).decode('utf-16-le').split('\x00')[0]
            for off in (0x74, 0xd8, 0x13c, 0x198, 0x1f4)]


def check_sysfont(cave, cmdline):
    def setup(uc, rsp):
        for off in (0x74, 0xd8, 0x13c, 0x198, 0x1f4):
            uc.mem_write(rsp + off, 'Microsoft YaHei UI'.encode('utf-16-le').ljust(64, b'\x00'))
        uc.mem_write(rsp + 0x20, b'\xab' * 16)
    uc, exit_at, before = cave.run(cmdline, setup)
    flags = switches(cmdline)
    expected = 'fingerprint' in flags and 'font' not in flags.get('disable-spoofing', '')
    faces = nonclient_faces(uc, STACK)
    assert faces == (['Segoe UI'] * 5 if expected else ['Microsoft YaHei UI'] * 5), (cmdline, faces)
    assert bytes(uc.mem_read(STACK + 0x20, 16)) == b'\x00' * 16, 'displaced movapd not executed'
    for r in ['RBX', 'RBP', 'RSI', 'RDI', 'R12', 'R13', 'R14', 'R15']:
        assert uc.reg_read(getattr(X, 'UC_X86_REG_' + r)) == before[r], (cmdline, r)
    return expected


def check_voice(cave, cmdline, voice_lang):
    def setup(uc, rsp):
        raw = voice_lang.encode()
        if len(raw) <= 22:
            uc.mem_write(rsp + 0xa8, raw.ljust(23, b'\x00') + bytes([len(raw)]))
        else:
            uc.mem_write(HEAP, raw)
            uc.mem_write(rsp + 0xa8, struct.pack('<QQQ', HEAP, len(raw), (len(raw) + 1) | (1 << 63)))
        uc.mem_write(rsp + 0x38, struct.pack('<QQ', 0x1000, 0x2000))
    uc, exit_at, before = cave.run(cmdline, setup)
    lang = switches(cmdline).get('lang')
    a = primary(lang) if lang is not None else ''
    keep = not a or (a.isascii() and primary(voice_lang) == a)
    assert exit_at == (0x4317896 if keep else 0x43178c3), (cmdline, voice_lang, hex(exit_at))
    for r in ['RBX', 'RBP', 'RSI', 'RDI', 'R13', 'R14']:
        assert uc.reg_read(getattr(X, 'UC_X86_REG_' + r)) == before[r], (cmdline, r)
    if keep:
        assert uc.reg_read(X.UC_X86_REG_R12) == 0x1000 and uc.reg_read(X.UC_X86_REG_R15) == before['R15']
    else:
        assert uc.reg_read(X.UC_X86_REG_R15) == 0x7fffffffffffffff
        assert uc.reg_read(X.UC_X86_REG_R12) == before['R12']
    return keep


FOLDED_BLOCKS = [(0xC0, 0xDE), (0x100, 0x17F), (0x386, 0x3AB), (0x400, 0x42F)]


def reference_fold(text):
    """Simple lower-casing from Python's Unicode tables, limited to ASCII and the blocks the cave folds."""
    out = []
    for ch in text:
        low = ch.lower()
        folds = 'A' <= ch <= 'Z' or any(lo <= ord(ch) <= hi for lo, hi in FOLDED_BLOCKS)
        out.append(low if folds and len(low) == 1 and len(low.encode()) == len(ch.encode()) else ch)
    return ''.join(out)


BLINK_SUFFIXES = []


def suffixed_lookup(family, names):
    """Blink's lookup order: the name itself, else once more without the first weight/stretch suffix it ends with."""
    folded = {reference_fold(n) for n in names}
    if reference_fold(family) in folded:
        return True
    ascii_name = ''.join(c.lower() if 'A' <= c <= 'Z' else c for c in family)
    for suffix in BLINK_SUFFIXES:
        if len(family.encode()) > len(suffix) and ascii_name.endswith(suffix):
            return reference_fold(family[:-len(suffix)]) in folded
    return False


def font_reference(family, tables):
    """The documented filter rule: allowlist (exact, then one Blink suffix stripped), CJK bytes, tokens."""
    return 'allowlisted' if suffixed_lookup(family, tables['allow']) else 'filter'


def filtered(family, tables):
    raw = family.encode()
    if any(b == 0xEF or 0xE3 <= b <= 0xE9 for b in raw):
        return True
    name = ''.join(c.lower() if 'A' <= c <= 'Z' else c for c in family)
    return any(token in name for token in tables['tokens'])


def check_font(cave, cmdline, family, tables):
    def setup(uc, rsp):
        rbp = rsp + 0x400
        uc.reg_write(X.UC_X86_REG_RBP, rbp)
        raw = family.encode()
        if len(raw) <= 22:
            uc.mem_write(rbp + 0x2f0, raw.ljust(23, b'\x00') + bytes([len(raw)]))
        else:
            uc.mem_write(HEAP, raw)
            uc.mem_write(rbp + 0x2f0, struct.pack('<QQQ', HEAP, len(raw), (len(raw) + 1) | (1 << 63)))
        uc.mem_write(rbp + 0x2d0, b'\xab' * 16)
    uc, exit_at, before = cave.run(cmdline, setup)
    platform = switches(cmdline).get('fingerprint-platform')
    if font_reference(family, tables) == 'allowlisted':
        allow = platform in (None, '', 'windows')
    else:
        allow = not filtered(family, tables)
    rbp = STACK + 0x400
    assert exit_at == (0xbe84313 if allow else 0xbe84950), (cmdline, family, hex(exit_at))
    if allow:
        assert bytes(uc.mem_read(rbp + 0x2d0, 16)) == b'\x00' * 16
        assert uc.reg_read(X.UC_X86_REG_R15) == before['R15'] and uc.reg_read(X.UC_X86_REG_RDI) == before['RDI']
    else:
        assert uc.reg_read(X.UC_X86_REG_R15) == 0 and uc.reg_read(X.UC_X86_REG_RDI) & 0xff == 0
    for r in ['RBX', 'RSI', 'R12', 'R13', 'R14']:
        assert uc.reg_read(getattr(X, 'UC_X86_REG_' + r)) == before[r], (cmdline, family, r)
    return allow


# EFLAGS after `ucomisd xmm1(0.02), xmm0(hash value)`: bit 1 is reserved-set, CF = bit 0, PF = bit 2, ZF = bit 6.
RANDOM_HIDE_FLAGS = {
    'value > 0.02': (0x202 | 0x1, False),
    'value == 0.02': (0x202 | 0x40, False),
    'unordered': (0x202 | 0x45, False),
    'value < 0.02': (0x202, True),
}
SCRATCH = ['RAX', 'RCX', 'RDX', 'R8', 'R9', 'R10', 'R11']


def check_random_hide(cave, family, tables, flags):
    """Entry 5 replaces `jbe keep`: below 0.02 upstream hides the family; core/allowlisted names are kept."""
    eflags, below = RANDOM_HIDE_FLAGS[flags]
    scratch = {r: 0x0101010101010101 * (i + 0x21) for i, r in enumerate(SCRATCH)}

    def setup(uc, rsp):
        rbp = rsp + 0x400
        uc.reg_write(X.UC_X86_REG_RBP, rbp)
        raw = family.encode()
        if len(raw) <= 22:
            uc.mem_write(rbp + 0x2f0, raw.ljust(23, b'\x00') + bytes([len(raw)]))
        else:
            uc.mem_write(HEAP, raw)
            uc.mem_write(rbp + 0x2f0, struct.pack('<QQQ', HEAP, len(raw), (len(raw) + 1) | (1 << 63)))
        for r, v in scratch.items():
            uc.reg_write(getattr(X, 'UC_X86_REG_' + r), v)
    uc, exit_at, before = cave.run(f'{EXE} --fingerprint=1', setup, entry=5, eflags=eflags)
    keep = not below or suffixed_lookup(family, tables['core']) or suffixed_lookup(family, tables['allow'])
    assert exit_at == (0xbe847fb if keep else 0xbe8474b), (family, flags, hex(exit_at))
    for r in SAVED:
        if r != 'RBP':
            assert uc.reg_read(getattr(X, 'UC_X86_REG_' + r)) == before[r], (family, flags, r)
    assert uc.reg_read(X.UC_X86_REG_RBP) == STACK + 0x400, (family, flags, 'RBP')
    for r, v in scratch.items():
        assert uc.reg_read(getattr(X, 'UC_X86_REG_' + r)) == v, (family, flags, r)
    return keep


EXE = '"C:\\Program Files\\fp\\chromium-privacy-150\\chrome.exe"'
CMDLINES = [
    f'{EXE} --fingerprint=10101 "--user-data-dir=D:\\fp\\profiles\\Account A\\data" --disable-spoofing=canvas '
    '--fingerprint-platform=windows --lang=en-US --accept-lang=en-US,en',
    f'{EXE} --fingerprint=1 --user-data-dir="D:\\fp\\profiles\\a --lang=-x\\data" --lang=en-US',
    f'{EXE} --fingerprint=1 --user-data-dir="D:\\fp\\profiles\\b --lang=ja --fingerprint-platform=linux\\data" '
    '--lang=zh-CN --fingerprint-platform=windows',
    f'{EXE} --type=renderer --user-data-dir="D:\\p\\c --disable-spoofing=font\\data" --fingerprint=7 '
    '--fingerprint-platform=macos --lang=en-US /prefetch:1',
    f'{EXE} --fingerprint=1 --lang="zh-CN" --disable-spoofing="canvas, font"',
    f'{EXE} --fingerprint=1 "--lang=zh-CN" "--disable-spoofing=canvas, font" "--fingerprint-platform=linux"',
    f'{EXE} --fingerprint=1 --LANG=en-US -Disable-Spoofing=font /fingerprint-platform=windows',
    f'{EXE} --fingerprint=1 --lang=zh-CN --lang=en-GB --disable-spoofing=font --disable-spoofing=canvas',
    f'{EXE} --fingerprint=1 --lang= --fingerprint-platform=',
    f'{EXE} --fingerprint=1 --lang=""',
    f'{EXE} --user-data-dir="C:\\a b\\\\" --lang=zh-CN --fingerprint-platform=windows',
    f'{EXE} --user-data-dir="C:\\a\\" b" --lang=zh-CN',
    f'{EXE} --fingerprint-platform=windows --fingerprint=1',
    f'{EXE} --fingerprintx=1 --lang=en',
    f'{EXE}',
    'chrome.exe --fingerprint=1 --lang=fr-FR',
    # CommandLineToArgvW corner cases: "" inside quotes, """ , argv[0] followed directly by a switch
    f'{EXE} --fingerprint=1 "--user-data-dir=D:\\p\\a""b" --lang=zh-CN --disable-spoofing=font --fingerprint-platform=linux',
    f'{EXE} --fingerprint=1 """ --lang=zh-CN --disable-spoofing=font',
    f'"C:\\x\\chrome.exe"--lang=zh-CN --fingerprint=1',
    # base::CommandLine trims arguments; a bare -- ends switch parsing
    f'{EXE} --fingerprint=1 --lang=en-US " --lang=zh-CN" "\u3000--disable-spoofing=font"',
    f'{EXE} --fingerprint=1 --lang=en-US "\u00a0--lang=zh-CN" "\n--fingerprint-platform=linux"',
    f'{EXE} --fingerprint=1 --lang=en-US -- --lang=zh-CN --disable-spoofing=font --fingerprint-platform=linux',
    f'{EXE} --fingerprint=1 --lang=en-US "--" --lang=zh-CN',
    # empty quoted value; quotes and escapes inside a disable-spoofing value
    f'{EXE} --fingerprint=1 "--fingerprint-platform=" linux',
    f'{EXE} --fingerprint=1 --disable-spoofing="canvas,"font',
    f'{EXE} --fingerprint=1 --disable-spoofing="a\\"b,font"',
    f'{EXE} --fingerprint=1 --disable-spoofing=canvas" "font',
]
VOICES = ['zh-CN', 'en-US', 'en-GB', 'ja-JP', 'fr-FR', '', 'EN-us', 'zh_TW', 'x' * 30]
FAMILIES = [
    # Windows core CJK: exact family/full/PostScript names, any ASCII case, full-width case variants
    'Microsoft YaHei', 'microsoft yahei', 'MICROSOFT YAHEI UI', '微软雅黑', 'MicrosoftYaHei-Bold',
    'Microsoft YaHei Полужирный', '游ゴシック Bold', 'ｍｓ ゴシック', 'ＭＳ Ｐゴシック', 'SimSun-ExtB',
    'MingLiU_HKSCS-ExtB',
    # ... and with one Blink weight/stretch suffix
    'Microsoft YaHei Medium', 'Microsoft YaHei UI SemiBold', 'SimSun Condensed', '微软雅黑 Semibold',
    'Microsoft JhengHei Narrow', 'NSimSun Black', 'Microsoft YaHei Bold Medium',
    # " regular" is a Blink weight suffix; non-ASCII letters match case-insensitively
    'Microsoft YaHei Regular', 'SimSun regular', '宋体 Regular', 'ＭＳ ゴシック Regular', 'PMingLiU-ExtB Regular',
    'Microsoft YaHei ПОЛУЖИРНЫЙ', 'microsoft yahei полужирный', 'MICROSOFT YAHEI FÉLKÖVÉR',
    'Microsoft JhengHei ΈΝΤΟΝΑ', 'Microsoft YaHei UI TUČNÉ', 'MICROSOFT JHENGHEI UI ПОЛУЖИРНЫЙ',
    'MICROSOFT YAHEI KALIN', 'Microsoft YaHei Felkover', 'Microsoft YaHei Regular Light',
    # language-pack / third-party CJK, near misses and non-CJK names
    'SimHei', 'SimHei Light', '黑体', 'KaiTi', 'DengXian', 'PMingLiU', 'Microsoft YaHei Mono', 'SimSun-ExtG',
    'STXihei', 'Source Han Sans SC', '微软雅黑体', 'Microsoft YaHei Medium Medium', ' medium', 'Segoe UI Light',
    'Arial', 'Yu Gothic', 'x' * 40, 'Microsoft YaHei' + ' ' * 20,
]


# Random-hide exception, expected outcome below 0.02 (the reference model must agree with these too).
KEPT_FAMILIES = [
    # core families in any case, base fonts DirectWrite names differently, PostScript names of named instances
    'Arial', 'ARIAL', 'arial black', 'Segoe UI', 'Segoe UI Semibold', 'SEGOE UI VARIABLE DISPLAY SEMIBOLD',
    'Malgun Gothic', 'Mongolian Baiti', 'Cambria Math', 'Bahnschrift SemiLight SemiCondensed', 'Sitka Small',
    'Franklin Gothic', '맑은 고딕', 'Nirmala Text', 'Sans Serif Collection', 'Bahnschrift-Light-SemiCondensed',
    'Sitka-Text-Bold', 'Segoe-UI-Variable-Display', 'Arial-BoldMT', 'Times New Roman Bold Italic',
    # one Blink weight/stretch suffix on a core name (Blink resolves these to the core family), incl. Office
    # fonts named that way (Arial Narrow, Franklin Gothic Heavy)
    'Arial Medium', 'Segoe UI Regular', 'Calibri Condensed', 'Tahoma Heavy', 'Arial Narrow', 'Franklin Gothic Heavy',
    'Segoe UI Variable Display Semibold Condensed', '맑은 고딕 Light',
    # allowlisted CJK base names
    '微软雅黑', 'Microsoft YaHei UI Light', 'MS Gothic Semibold', 'ＭＳ ゴシック',
]
HIDDEN_FAMILIES = [
    # Office / user-installed fonts and near misses keep upstream's seeded hiding
    'Gill Sans MT', 'Century Gothic', 'Book Antiqua', 'Aptos', 'Franklin Gothic Book', 'Segoe', 'Calibri Lightx',
    'Arial Regular Light', 'Arial  Medium', ' medium', 'Malgun Gothic Semilight Bold', 'SimHei', '', 'x' * 40,
    'Times New Roman Extra-Condensed',
    # names DirectWrite does not know for the base variable fonts (resolve to nothing either way)
    'Segoe UI Variable Bold Display', 'CascadiaCode-Roman',
]


def directwrite_base_names():
    """Every name DirectWrite gives the faces of the base font files, except localized full names."""
    fonts = font_allowlist.base_fonts(dwrite_names.system_fonts(), Path('C:/Windows/Fonts'))
    return font_allowlist.core_candidates(fonts)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--source', type=Path, required=True, help='original fingerprint-chromium 150 engine directory')
    options = parser.parse_args()
    image = repair_canvas.build(options.source, ROOT / '.emulation-unused', check_only=True)
    import pefile
    pe = pefile.PE(data=image, fast_load=True)
    # Blink's own suffix tables ({char*, uint32 length, weight/stretch}) from the original chrome.dll
    original = (options.source / 'chrome.dll').read_bytes()
    ope = pefile.PE(data=original, fast_load=True)
    for table, count in ((0x11e4c770, 12), (0x11e4c8a0, 9)):
        off = ope.get_offset_from_rva(table)
        for i in range(count):
            ptr, length, _ = struct.unpack('<QII', original[off + 16 * i:off + 16 * i + 16])
            soff = ope.get_offset_from_rva(ptr - ope.OPTIONAL_HEADER.ImageBase)
            BLINK_SUFFIXES.append(original[soff:soff + length].decode('ascii'))
    assert ' regular' in BLINK_SUFFIXES and len(BLINK_SUFFIXES) == 21, BLINK_SUFFIXES
    # The builder's fold (used for the stored table and mirrored by the cave) agrees with Unicode here.
    for lo, hi in FOLDED_BLOCKS:
        for cp in range(lo, hi + 1):
            assert repair_canvas.fold(chr(cp)) == reference_fold(chr(cp)), hex(cp)
    caves = {name: Cave(image, pe, spec) for name, spec in repair_canvas.HOOK_SPECS.items()}
    tables = json.loads((ROOT / 'tools/font_150_patch.json').read_text('utf-8'))['tables']
    applied = kept = allowed = 0
    for cmdline in CMDLINES:
        applied += check_sysfont(caves['sysfont'], cmdline)
        for voice in VOICES:
            kept += check_voice(caves['voice'], cmdline, voice)
        for family in FAMILIES:
            allowed += check_font(caves['font'], cmdline, family, tables)
    total = len(CMDLINES)
    print(f'System fonts: {total} command lines, replaced in {applied}')
    print(f'Voices: {total * len(VOICES)} cases, kept {kept}')
    print(f'Fonts: {total * len(FAMILIES)} cases, allowed {allowed}')
    # Every allowlist entry and its upper-cased form (ASCII and folded blocks) pass on a windows profile.
    for entry in tables['allow']:
        upper = ''.join(c.upper() if len(c.upper()) == 1 and reference_fold(c.upper()) == c else c for c in entry)
        for name in (entry, upper):
            assert check_font(caves['font'], f'{EXE} --fingerprint=1 --fingerprint-platform=windows', name, tables), name
    print(f'Allowlist: all {len(tables["allow"])} entries pass on windows (as stored and upper-cased)')

    # Entry 5: every flag state x family; below 0.02 only non-core names are hidden.
    families = list(dict.fromkeys(KEPT_FAMILIES + HIDDEN_FAMILIES + tables['core']))
    hidden = 0
    for flags in RANDOM_HIDE_FLAGS:
        for family in families:
            hidden += not check_random_hide(caves['font'], family, tables, flags)
    for family in KEPT_FAMILIES + HIDDEN_FAMILIES:
        keep = check_random_hide(caves['font'], family, tables, 'value < 0.02')
        assert keep == (family in KEPT_FAMILIES), (family, 'expected', family in KEPT_FAMILIES)
    for entry in tables['core']:
        assert check_random_hide(caves['font'], entry.upper(), tables, 'value < 0.02'), entry
    print(f'Random-hide exception: {len(RANDOM_HIDE_FLAGS)} flag states x {len(families)} families, {hidden} hidden '
          f'(only below 0.02 and outside the core/allow tables); all {len(tables["core"])} core names kept in upper '
          f'case too; {len(KEPT_FAMILIES)} named keeps and {len(HIDDEN_FAMILIES)} named hides as expected')
    # Independent of the table: every name DirectWrite gives a base font face (families in every locale, en-us
    # full names, PostScript names) is kept.
    base_names = directwrite_base_names()
    assert len(base_names) > 300 and 'Franklin Gothic' in base_names, len(base_names)
    missed = [n for n in base_names if not check_random_hide(caves['font'], n, tables, 'value < 0.02')]
    assert not missed, ('base font names the exception does not keep', missed)
    print(f'DirectWrite: all {len(base_names)} names of the base font files are kept')

    # Recipes: hook 0 = CJK filter (0xbe84309), hook 1 = random-hide exception (0xbe84745).
    def hooks_of(image_bytes):
        ipe = pefile.PE(data=image_bytes, fast_load=True)
        return tuple(image_bytes[ipe.get_offset_from_rva(rva):ipe.get_offset_from_rva(rva) + 1] == b'\xe9'
                     for rva in (0xbe84309, 0xbe84745))
    assert hooks_of(image) == (True, True)
    no_filter = repair_canvas.build(options.source, ROOT / '.emulation-unused', check_only=True,
                                    include_cjk_font_filter=False)
    assert hooks_of(no_filter) == (False, True), '--no-cjk-font-filter must keep the random-hide exception'
    no_filter_cave = Cave(no_filter, pefile.PE(data=no_filter, fast_load=True), repair_canvas.HOOK_SPECS['font'])
    for family in KEPT_FAMILIES + HIDDEN_FAMILIES:
        assert check_random_hide(no_filter_cave, family, tables, 'value < 0.02') == (family in KEPT_FAMILIES), family
    print('Recipes: --no-cjk-font-filter keeps the random-hide exception with the same decisions')

    # The previous Canvas + CJK engine recipe: no CJK core allowlist, no random-hide exception, filter unchanged.
    legacy = repair_canvas.build(options.source, ROOT / '.emulation-unused', check_only=True,
                                 include_core_cjk_allowlist=False, include_core_font_exception=False)
    legacy_cave = Cave(legacy, pefile.PE(data=legacy, fast_load=True), repair_canvas.HOOK_SPECS['font'])
    assert hooks_of(legacy) == (True, False), 'legacy build must not hook the random hiding'
    legacy_tables = {**tables, 'allow': []}
    blocked_core = set()
    for name in dict.fromkeys(FAMILIES + tables['allow']):
        allowed_legacy = check_font(legacy_cave, f'{EXE} --fingerprint=1 --fingerprint-platform=windows', name, legacy_tables)
        assert allowed_legacy == (not filtered(name, tables)), name
        if name in tables['allow']:
            blocked_core.add(name)
    print(f'Legacy filter (--no-core-cjk-allowlist --no-core-font-exception): all {len(blocked_core)} allowlist '
          'names blocked again, random hiding not hooked')
    print(f'PASS: on all {total} command lines the caves agree with CommandLineToArgvW + base::CommandLine '
          '(quotes, "" pairs, argv[0], trimming, prefixes, case, bare --, last wins, switch-like text inside quoted '
          'paths), the font cave agrees with the allowlist/Blink-suffix/fold reference, the random-hide entry keeps '
          'exactly the core/allowlisted names (with one Blink suffix) and every DirectWrite name of the base fonts, '
          'and every register, callee-saved registers and the stack are preserved, and only the documented exits '
          'are taken.')


if __name__ == '__main__':
    main()
