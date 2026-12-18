"""Regenerate the font name tables in font_150_patch.json from local font files.

allow: the Windows core-CJK allowlist used by the CJK filter.

Only fonts that ship in every Windows 10/11 image are read (Microsoft's windows_10/11_font_list
base table): Microsoft YaHei / JhengHei (+UI, Light, Bold), SimSun / NSimSun / SimSun-ExtB, the
MingLiU *-ExtB faces, Yu Gothic and MS Gothic. Family (1, 16, 21), full (4) and PostScript (6) names
in every language are collected, because Blink resolves font-family names and @font-face local()
names against all of them. Only names that the filter's CJK-byte or token rules would otherwise
block are kept. DirectWrite matches names case-insensitively: the runtime compare folds ASCII and
the 2-byte Latin/Greek/Cyrillic letters (repair_canvas.fold); full-width Latin letters (3-byte UTF-8)
are listed in every case variant instead.

core: names kept by the exception to fingerprint-chromium's seeded random font hiding, taken from
DirectWrite (tools/dwrite_names.py), which is what Chromium resolves names with. Base files are the
font files in the Windows Fonts folder holding a face whose en-us Win32 family is in CORE_FAMILIES (the
families of Microsoft's windows_11_font_list base table, incl. legacy face families and the
Bahnschrift named instances) or EXTRA_FAMILIES. For every face and variable-font named instance in
those files: the WWS, typographic and Win32 family names in every locale (CSS font-family matches
WWS families in any locale, e.g. "Franklin Gothic", "맑은 고딕"), the en-us full name and the
PostScript names (@font-face local() matches PostScript, then full names). Names the allow table or
an earlier core entry already covers, exactly or with one Blink suffix stripped, are left out.
Localized full names (e.g. "Arial Fett") are not listed: they would not fit the code cave.

  python tools/font_allowlist.py                 # print both tables
  python tools/font_allowlist.py --write         # update tools/font_150_patch.json
"""
import argparse
import itertools
import json
from pathlib import Path
import struct
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from repair_canvas import fold  # noqa: E402  same case fold as the runtime allowlist compare
import dwrite_names  # noqa: E402
BASE_FILES = ['msyh.ttc', 'msyhbd.ttc', 'msyhl.ttc', 'msjh.ttc', 'msjhbd.ttc', 'msjhl.ttc', 'simsun.ttc',
              'simsunb.ttf', 'mingliub.ttc', 'YuGothB.ttc', 'YuGothL.ttc', 'YuGothM.ttc', 'YuGothR.ttc',
              'msgothic.ttc']
NAME_IDS = {1, 4, 6, 16, 21}
CORE_FAMILIES = [
    'Arial', 'Arial Black', 'Bahnschrift', 'Bahnschrift Light', 'Bahnschrift SemiLight',
    'Bahnschrift SemiBold', 'Bahnschrift Condensed', 'Bahnschrift SemiCondensed',
    'Bahnschrift Light Condensed', 'Bahnschrift SemiLight Condensed', 'Bahnschrift SemiBold Condensed',
    'Bahnschrift Light SemiCondensed', 'Bahnschrift SemiLight SemiCondensed',
    'Bahnschrift SemiBold SemiCondensed', 'Calibri', 'Calibri Light', 'Cambria', 'Cambria Math', 'Candara',
    'Candara Light', 'Cascadia Code', 'Cascadia Code ExtraLight', 'Cascadia Code Light',
    'Cascadia Code SemiLight', 'Cascadia Code SemiBold', 'Cascadia Mono', 'Cascadia Mono ExtraLight',
    'Cascadia Mono Light', 'Cascadia Mono SemiLight', 'Cascadia Mono SemiBold', 'Comic Sans MS', 'Consolas',
    'Constantia', 'Corbel', 'Corbel Light', 'Courier New', 'Ebrima', 'Franklin Gothic Medium', 'Gabriola',
    'Gadugi', 'Georgia', 'HoloLens MDL2 Assets', 'Impact', 'Ink Free', 'Javanese Text', 'Leelawadee UI',
    'Leelawadee UI Semilight', 'Lucida Console', 'Lucida Sans Unicode', 'Malgun Gothic',
    'Malgun Gothic Semilight', 'Marlett', 'Microsoft Himalaya', 'Microsoft New Tai Lue', 'Microsoft PhagsPa',
    'Microsoft Sans Serif', 'Microsoft Tai Le', 'Microsoft Yi Baiti', 'Mongolian Baiti', 'MS Gothic',
    'MS PGothic', 'MS UI Gothic', 'MV Boli', 'Myanmar Text', 'Nirmala UI', 'Nirmala UI Semilight',
    'Palatino Linotype', 'Segoe Fluent Icons', 'Segoe MDL2 Assets', 'Segoe Print', 'Segoe Script', 'Segoe UI',
    'Segoe UI Light', 'Segoe UI Semilight', 'Segoe UI Semibold', 'Segoe UI Black', 'Segoe UI Emoji',
    'Segoe UI Historic', 'Segoe UI Symbol', 'Segoe UI Variable', 'Segoe UI Variable Display',
    'Segoe UI Variable Display Light', 'Segoe UI Variable Display Semilight',
    'Segoe UI Variable Display Semibold', 'Segoe UI Variable Small', 'Segoe UI Variable Small Light',
    'Segoe UI Variable Small Semilight', 'Segoe UI Variable Small Semibold', 'Segoe UI Variable Text',
    'Segoe UI Variable Text Light', 'Segoe UI Variable Text Semilight', 'Segoe UI Variable Text Semibold',
    'Sitka', 'Sitka Banner', 'Sitka Banner Semibold', 'Sitka Display', 'Sitka Display Semibold',
    'Sitka Heading', 'Sitka Heading Semibold', 'Sitka Small', 'Sitka Small Semibold', 'Sitka Subheading',
    'Sitka Subheading Semibold', 'Sitka Text', 'Sitka Text Semibold', 'Sylfaen', 'Symbol', 'Tahoma',
    'Times New Roman', 'Trebuchet MS', 'Verdana', 'Webdings', 'Wingdings', 'Yu Gothic', 'Yu Gothic Light',
    'Yu Gothic Medium', 'Yu Gothic UI', 'Yu Gothic UI Light', 'Yu Gothic UI Semilight',
    'Yu Gothic UI Semibold',
]
# In the Windows 11 24H2 image (same OS-image date and TrustedInstaller owner as arial.ttf), not in the list.
EXTRA_FAMILIES = ['Sans Serif Collection']
FAMILY_KEYS = ('wws', 'typographic', 'win32')


def faces(data):
    """(tables, name records) per font in a TTF/OTF/TTC; records are (platform, language, name id, text)."""
    offsets = [0]
    if data[:4] == b'ttcf':
        count = struct.unpack('>I', data[8:12])[0]
        offsets = list(struct.unpack(f'>{count}I', data[12:12 + 4 * count]))
    for base in offsets:
        tables = {}
        for i in range(struct.unpack('>H', data[base + 4:base + 6])[0]):
            tag, _, offset, length = struct.unpack('>4sIII', data[base + 12 + 16 * i:base + 28 + 16 * i])
            tables[tag] = (offset, length)
        offset = tables[b'name'][0]
        _, count, strings = struct.unpack('>HHH', data[offset:offset + 6])
        records = []
        for i in range(count):
            platform, encoding, language, name_id, length, start = struct.unpack(
                '>HHHHHH', data[offset + 6 + 12 * i:offset + 18 + 12 * i])
            if platform in (0, 3) and not (platform == 3 and encoding not in (0, 1, 10)):
                raw = data[offset + strings + start:offset + strings + start + length]
                records.append((platform, language, name_id, raw.decode('utf-16-be')))
        yield tables, records


def names(path):
    return {text for _, records in faces(path.read_bytes()) for _, _, name_id, text in records if name_id in NAME_IDS}


def blocked(name, tokens):
    encoded = name.encode('utf-8')
    if any(b == 0xEF or 0xE3 <= b <= 0xE9 for b in encoded):
        return True
    folded = ''.join(c.lower() if 'A' <= c <= 'Z' else c for c in name)
    return any(token in folded for token in tokens)


def fullwidth_variants(name):
    slots = [i for i, c in enumerate(name) if '\uff21' <= c <= '\uff3a' or '\uff41' <= c <= '\uff5a']
    variants = []
    for choice in itertools.product((0, 1), repeat=len(slots)):
        chars = list(name)
        for flag, i in zip(choice, slots):
            upper = chr(ord(chars[i]) - 0x20) if chars[i] >= '\uff41' else chars[i]
            chars[i] = upper if flag == 0 else chr(ord(upper) + 0x20)
        variants.append(''.join(chars))
    return variants


def build_list(font_dir, tokens):
    collected = set()
    for file in BASE_FILES:
        path = font_dir / file
        if not path.is_file():
            raise FileNotFoundError(f'{path} is missing; run on a stock Windows 10/11 font directory')
        collected |= names(path)
    out, seen = [], set()
    for name in sorted(collected, key=lambda n: (n.casefold(), n)):
        if not blocked(name, tokens):
            continue
        for variant in fullwidth_variants(name):
            key = fold(variant)
            if key not in seen:
                seen.add(key)
                out.append(variant)
    return out


def covered(name, folded, suffixes):
    """The cave's lookup_suffixed: the name, or the name minus the first Blink suffix it ends with."""
    if fold(name) in folded:
        return True
    lower = ''.join(c.lower() if 'A' <= c <= 'Z' else c for c in name)
    for suffix in suffixes:
        if len(name.encode()) > len(suffix) and lower.endswith(suffix):
            return fold(name[:-len(suffix)]) in folded
    return False


def base_fonts(fonts, font_dir):
    """DirectWrite entries of the base files (see the module docstring)."""
    wanted = {fold(n) for n in CORE_FAMILIES + EXTRA_FAMILIES}
    root = str(font_dir.resolve()).lower().rstrip('\\') + '\\'
    local = [f for f in fonts if f['file'] and f['file'].lower().startswith(root)]
    files = {f['file'].lower() for f in local
             if {fold(n) for loc, n in f['win32'] if loc.lower() == 'en-us'} & wanted}
    return [f for f in local if f['file'].lower() in files]


def core_candidates(base):
    """Family names (every locale), then en-us full names, then PostScript names, each sorted."""
    def order(names):
        return sorted(set(names), key=lambda n: (n.casefold(), n))
    families = order(n for f in base for key in FAMILY_KEYS for _, n in f[key])
    full = order(n for f in base for loc, n in f['full'] if loc.lower() == 'en-us')
    postscript = order(n for f in base for _, n in f['postscript'])
    return families + full + postscript


def build_core(font_dir, allow, suffixes):
    out = list(CORE_FAMILIES + EXTRA_FAMILIES)
    folded = {fold(n) for n in out + allow}
    for name in core_candidates(base_fonts(dwrite_names.system_fonts(), font_dir)):
        if name and not covered(name, folded, suffixes):
            out.append(name)
            folded.add(fold(name))
    return out


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--fonts', type=Path, default=Path('C:/Windows/Fonts'))
    parser.add_argument('--write', action='store_true')
    options = parser.parse_args()
    spec_path = HERE / 'font_150_patch.json'
    spec = json.loads(spec_path.read_text('utf-8'))
    allow = build_list(options.fonts, spec['tables']['tokens'])
    core = build_core(options.fonts, allow, spec['tables']['suffixes'])
    if options.write:
        spec['tables']['allow'] = allow
        spec['tables']['core'] = core
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + '\n', 'utf-8', newline='\n')
    for label, table in (('allow', allow), ('core', core)):
        print(f'{label}: {len(table)} names, {sum(len(n.encode()) + 1 for n in table) + 1} table bytes')
        for name in table:
            print(' ', name)
