"""Build an independent privacy hotfix engine for fingerprint-chromium 150.0.7871.186 x64.

Patches (all checked against the original bytes before anything is written):
  * Canvas readback/measureText repair (canvas_150_patch.json, always applied).
  * Two hooks of font_150_patch.json: the CJK font filter with a Windows core-CJK allowlist, and an
    exception for the fonts every Windows ships to fingerprint-chromium's seeded random font hiding.
  * System UI font names -> "Segoe UI" for CSS system fonts (sysfont_150_patch.json).
  * Speech voices limited to the --lang language (voice_150_patch.json).

The hook patches live in the dead tail of the replaced Canvas loop (canvas_150_patch.json
"dead_region", whose original bytes are checked by SHA-256). Every patched span is byte-checked
at its hook site; caves may not overlap each other or any Canvas patch.

Engines the launcher recognizes:
  chromium-privacy-150          default build (all patches)
  chromium-canvas-font-fixed-150  --no-system-font-names --no-voice-filter --no-core-cjk-allowlist
                                  --no-core-font-exception
                                  (same font behavior as the previous Canvas + CJK engine; code layout differs)
  chromium-canvas-fixed-150     --no-cjk-font-filter --no-core-font-exception --no-system-font-names
                                  --no-voice-filter (byte-identical to the previous Canvas-only engine)

Requires pefile and keystone-engine. Never changes the source engine or profiles.

构建是原子的：先在 <目标>.partial-<pid> 里复制原内核、写入补丁后的 chrome.dll 和构建清单 fp-engine.json
（schema、id = 目录名、recipe、sourceVersion、chromeDllSize、builtAt）并回读核对，全部通过后才改名成目标目录，
所以目标目录一出现就带着清单。以前被强行中断的构建留下的 <目标>.partial-* 只在开始构建时列出（可以删除），不自动删除。
启动器选用补丁内核时核对清单的 id、配方和 chrome.dll 大小，对不上就拒绝启动；没有清单的旧构建照常启动（显示“未验证”）。

--export-patch <文件> 不构建内核，只把默认配方（privacy）的改动写成 data/engine_privacy_150.json：chrome.dll 里每处改动的
文件偏移和新字节，加上原文件与结果文件的大小和 SHA-256。安装脚本和界面的「安装最新内核」用它在本机构建（fp-engine.ps1，
不需要 Python）；改了任何补丁后要重新导出，tests/test_engine_build.py 会核对两边逐字节一致。
"""
import hashlib
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil

import keystone
import pefile


HERE = Path(__file__).resolve().parent
HOOK_SPECS = {
    'font': 'font_150_patch.json',
    'sysfont': 'sysfont_150_patch.json',
    'voice': 'voice_150_patch.json',
}


def _hex(value):
    return int(value, 16)


def _strip_comment(line):
    stripped = line.strip()
    if stripped.startswith(';'):
        return ''
    if stripped.startswith(('.utf16z', '.ascii')):
        return stripped
    return stripped.split(';', 1)[0].rstrip()


def fold_char(ch):
    """Case fold used by the font name tables: ASCII A-Z plus the 2-byte UTF-8 letters of Latin-1,
    Latin Extended-A, Greek and Cyrillic (simple lowercase). Must match table_lookup in
    font_cjk_filter_x64.asm. Dotless/dotted I (U+0130/U+0131) are left alone, as DirectWrite does."""
    cp = ord(ch)
    if 0x41 <= cp <= 0x5A or (0xC0 <= cp <= 0xDE and cp != 0xD7):
        return chr(cp + 0x20)
    if 0x100 <= cp <= 0x17F:
        if cp in (0x130, 0x131):
            return ch
        if cp == 0x178:
            return '\u00ff'
        if (cp <= 0x137 or 0x14A <= cp <= 0x177) and cp % 2 == 0:
            return chr(cp + 1)
        if (0x139 <= cp <= 0x148 or 0x179 <= cp <= 0x17E) and cp % 2 == 1:
            return chr(cp + 1)
        return ch
    if cp == 0x386:
        return '\u03ac'
    if 0x388 <= cp <= 0x38A:
        return chr(cp + 0x25)
    if cp == 0x38C:
        return '\u03cc'
    if cp in (0x38E, 0x38F):
        return chr(cp + 0x3F)
    if 0x391 <= cp <= 0x3AB and cp != 0x3A2:
        return chr(cp + 0x20)
    if 0x400 <= cp <= 0x40F:
        return chr(cp + 0x50)
    if 0x410 <= cp <= 0x42F:
        return chr(cp + 0x20)
    return ch


def fold(text):
    return ''.join(fold_char(ch) for ch in text)


def _table_bytes(entries):
    data = bytearray()
    for entry in entries:
        encoded = fold(entry).encode('utf-8')
        if not encoded or b'\x00' in encoded:
            raise ValueError(f'Invalid table entry {entry!r}')
        data += encoded + b'\x00'
    return bytes(data + b'\x00')


def _suffix_bytes(entries):
    data = bytearray()
    for entry in entries:
        encoded = entry.lower().encode('ascii')
        if not 0 < len(encoded) < 256:
            raise ValueError(f'Invalid suffix {entry!r}')
        data += bytes([len(encoded)]) + encoded
    return bytes(data + b'\x00')


def _byte_lines(data):
    return [('.byte ' + ', '.join(f'0x{b:02x}' for b in data[i:i + 16])) for i in range(0, len(data), 16)]


def preprocess(paths, tables=None):
    """Join assembly files, drop comments and expand .utf16z/.table/.suffixes into .short/.byte."""
    out = []
    for path in paths:
        for raw in (HERE / path).read_text('utf-8').splitlines():
            line = _strip_comment(raw).strip()
            if not line:
                continue
            match = re.fullmatch(r'\.utf16z\s+"([ -~]*)"', line)
            if match:
                units = [ord(c) for c in match.group(1)] + [0]
                out.append('.short ' + ', '.join(f'0x{u:04x}' for u in units))
                continue
            match = re.fullmatch(r'\.(table|suffixes)\s+(\w+)', line)
            if match:
                kind, name = match.groups()
                if not tables or name not in tables:
                    raise ValueError(f'{path}: unknown table {name}')
                encode = _table_bytes if kind == 'table' else _suffix_bytes
                out.extend(_byte_lines(encode(tables[name])))
                continue
            out.append(line)
    return '\n'.join(out)


def _check_identity(pe, data, spec, label):
    if len(data) != spec['dll_size']:
        raise ValueError(f'{label}: unsupported chrome.dll size; only the documented 150 x64 build is supported')
    if pe.FILE_HEADER.Machine != spec['machine']:
        raise ValueError(f'{label}: unsupported PE architecture')


def _hook_changes(pe, data, assembler, version, dead_lo, dead_hi, spec_name, table_overrides=None,
                  hook_indices=None):
    """Byte changes for one hook spec; hook_indices selects hooks of a multi-hook spec (default: all)."""
    spec = json.loads((HERE / spec_name).read_text('utf-8'))
    if table_overrides:
        spec['tables'] = {**spec.get('tables', {}), **table_overrides}
    label = spec.get('name', spec_name)
    if version != spec['version']:
        raise ValueError(f'{label}: spec version {spec["version"]} does not match chrome.dll {version}')
    _check_identity(pe, data, spec, label)

    cave_rva = _hex(spec['cave']['rva'])
    cave_end = _hex(spec['cave']['end_rva'])
    if not (dead_lo <= cave_rva < cave_end <= dead_hi):
        raise ValueError(f'{label}: cave {cave_rva:#x}-{cave_end:#x} is outside the Canvas dead region')
    code = bytes(assembler.asm(preprocess(spec['assembly'], spec.get('tables')), addr=cave_rva)[0])
    if len(code) > cave_end - cave_rva:
        raise ValueError(f'{label}: {len(code)} bytes do not fit the {cave_end - cave_rva}-byte cave')

    hooks = spec.get('hooks')
    if hooks is not None:
        # A cave with several hooks starts with one 5-byte near jmp (E9 rel32) per hook, in hook order,
        # so hook i enters at offset 5*i. Offset 0 is a jmp, so offset 5 is an instruction boundary, and so on.
        if [hook['entry'] for hook in hooks] != list(range(0, 5 * len(hooks), 5)):
            raise ValueError(f'{label}: hook entries must be 0, 5, 10, ... in order')
        for hook in hooks:
            if code[hook['entry']] != 0xE9:
                raise ValueError(f'{label}: cave entry {hook["entry"]} is not a 5-byte jmp stub')
    changes = []
    selected = [dict(spec['hook'], entry=0)] if not hooks else \
        hooks if hook_indices is None else [hooks[i] for i in hook_indices]
    for hook in selected:
        hook_rva = _hex(hook['rva'])
        hook_off = pe.get_offset_from_rva(hook_rva)
        before = bytes.fromhex(hook['before'])
        if data[hook_off:hook_off + len(before)] != before:
            raise ValueError(f'{label}: unsupported/modified chrome.dll, original code differs at RVA {hook_rva:#x}')
        if len(before) < 5:
            raise ValueError(f'{label}: hook span too short for a rel32 jump')
        entry = hook['entry']
        jump = bytes(assembler.asm(f'jmp {cave_rva + entry:#x}', addr=hook_rva)[0])
        if len(jump) != 5:
            raise ValueError(f'{label}: unexpected hook jump encoding')
        changes.append((hook_rva, jump + b'\x90' * (len(before) - len(jump))))
    return label, changes + [(cave_rva, code)]


def recipe_name(cjk_font_filter, system_font_names, voice_filter, core_cjk_allowlist, core_font_exception):
    """构建配方名（写进 fp-engine.json）：三个标准配方对应启动器认识的三个补丁内核目录，其余组合为 custom:…。"""
    patches = (cjk_font_filter, system_font_names, voice_filter, core_font_exception)
    if all(patches) and core_cjk_allowlist:
        return 'privacy'
    if cjk_font_filter and not (system_font_names or voice_filter or core_font_exception or core_cjk_allowlist):
        return 'canvas-font'
    if not any(patches):
        return 'canvas'
    enabled = [name for name, on in (('cjk-font-filter', cjk_font_filter),
                                     ('core-cjk-allowlist', cjk_font_filter and core_cjk_allowlist),
                                     ('core-font-exception', core_font_exception),
                                     ('system-font-names', system_font_names), ('voice-filter', voice_filter)) if on]
    return 'custom:canvas+' + '+'.join(enabled)


def _verify_build(source, partial, data, changes):
    """回读核对：chrome.dll 与补丁后的内容逐字节相同（补丁处再单独核对一次），其余文件与原内核一一对应、大小相同
    （fp-engine.json 是这次构建写的，由 write_engine 单独核对）。"""
    with (partial / 'chrome.dll').open('rb') as stream:
        for offset, blob in changes:
            stream.seek(offset)
            if stream.read(len(blob)) != blob:
                raise OSError('补丁字节没有正确写入')
        stream.seek(0)
        chunk = 1 << 24
        for start in range(0, len(data), chunk):
            if stream.read(chunk) != data[start:start + chunk]:
                raise OSError('chrome.dll 回读的内容与写入的不一致')
        if stream.read(1):
            raise OSError('chrome.dll 比写入的内容长')
    for path in source.rglob('*'):
        copy = partial / path.relative_to(source)
        if path.is_dir():
            if not copy.is_dir():
                raise OSError(f'复制不完整，缺少目录：{copy}')
        elif path not in (source / 'chrome.dll', source / 'fp-engine.json') and (
                not copy.is_file() or copy.stat().st_size != path.stat().st_size):
            raise OSError(f'复制不完整：{copy}')


def report_stale_partials(destination):
    """列出同一目标以前被强行中断（断电、结束任务）的构建留下的 <目标>.partial-*：只提示可以删除，不自动删除
    （进程号会被复用，没法可靠判断它是不是还在用）。"""
    prefix = f'{destination.name}.partial-'
    stale = sorted(p for p in destination.parent.iterdir() if p.is_dir() and p.name.startswith(prefix)) \
        if destination.parent.is_dir() else []
    for path in stale:
        print(f'提示：{path} 是以前中断的构建留下的临时目录（可能有几百 MB），确认没有构建在运行后可以删除；不会自动删除。')
    return stale


def write_engine(source, destination, data, changes, recipe, version):
    """先在 <目标>.partial-<pid> 里构建：复制原内核、写入补丁后的 chrome.dll 和构建清单 fp-engine.json、回读核对，
    全部通过后才改名成目标目录（目标目录一出现就带着清单）。中途失败会删掉临时目录，目标目录不会出现；返回清单内容。"""
    source, destination = Path(source), Path(destination)
    partial = destination.with_name(f'{destination.name}.partial-{os.getpid()}')
    for path in (destination, partial):
        if path.exists():
            raise FileExistsError(f'已存在，不会覆盖：{path}')
    report_stale_partials(destination)
    data = bytes(data)
    manifest = {'schema': 1, 'id': destination.name, 'recipe': recipe, 'sourceVersion': version,
                'chromeDllSize': len(data), 'builtAt': datetime.now().astimezone().isoformat(timespec='seconds')}
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + '\n'
    try:
        shutil.copytree(source, partial)
        (partial / 'chrome.dll').write_bytes(data)
        (partial / 'fp-engine.json').write_text(text, encoding='utf-8', newline='\n')
        _verify_build(source, partial, data, changes)
        if (partial / 'fp-engine.json').read_bytes() != text.encode('utf-8'):
            raise OSError('fp-engine.json 回读的内容与写入的不一致')
        partial.rename(destination)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return manifest


def export_patch(path, original, patched, changes, recipe, version):
    """把 chrome.dll 的改动写成补丁文件（schema 1）：改动按偏移排序、互不重叠，连同两边的大小和 SHA-256。
    fp-engine.ps1 按它在本机构建，构建前后都核对 SHA-256，所以不另存改动前的字节。"""
    if recipe != 'privacy':
        raise ValueError(f'Only the default recipe can be exported, not {recipe}')
    original, patched = bytes(original), bytes(patched)
    spans = sorted((offset, bytes(blob)) for offset, blob in changes)
    rebuilt = bytearray(original)
    for offset, blob in spans:
        rebuilt[offset:offset + len(blob)] = blob
    if bytes(rebuilt) != patched:
        raise ValueError('The exported changes do not reproduce the patched chrome.dll')
    patch = {'schema': 1, 'id': 'chromium-privacy-150', 'recipe': recipe, 'sourceVersion': version,
             'chromeDllSize': len(original), 'sourceSha256': hashlib.sha256(original).hexdigest(),
             'resultSha256': hashlib.sha256(patched).hexdigest(),
             'changes': [{'offset': offset, 'bytes': blob.hex()} for offset, blob in spans]}
    Path(path).write_text(json.dumps(patch, ensure_ascii=False, indent=1) + '\n', encoding='utf-8', newline='\n')
    return patch


def build(source, destination, include_cjk_font_filter=True, include_system_font_names=True,
          include_voice_filter=True, include_core_cjk_allowlist=True, include_core_font_exception=True,
          check_only=False, export=None):
    source = source.resolve(strict=True)
    if destination is None:
        if not (check_only or export):
            raise ValueError('A destination is required to build an engine')
    else:
        destination = destination.resolve()
        if destination == source or destination.is_relative_to(source):
            raise ValueError('Destination must be outside the original engine directory')
        if destination.exists() and not (check_only or export):
            raise FileExistsError(f'Refusing to overwrite {destination}')
    if not (source / 'chrome.exe').is_file():
        raise FileNotFoundError(source / 'chrome.exe')
    spec = json.loads((HERE / 'canvas_150_patch.json').read_text('utf-8'))
    data = bytearray((source / 'chrome.dll').read_bytes())
    if len(data) != spec['dll_size']:
        raise ValueError('Unsupported chrome.dll size; only the documented 150 x64 build is supported')
    pe = pefile.PE(data=data, fast_load=True)
    if pe.FILE_HEADER.Machine != spec['machine'] or pe.OPTIONAL_HEADER.DATA_DIRECTORY[4].Size:
        raise ValueError('Unsupported PE architecture or signed binary; no signature checks are disabled')
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
    version = pe.VS_FIXEDFILEINFO[0]
    actual = '.'.join(map(str, [version.FileVersionMS >> 16, version.FileVersionMS & 65535,
                                version.FileVersionLS >> 16, version.FileVersionLS & 65535]))
    if actual != spec['version']:
        raise ValueError(f'Unsupported chrome.dll version: {actual}')
    assembler = keystone.Ks(keystone.KS_ARCH_X86, keystone.KS_MODE_64)

    patches = []  # (rva, bytes, label)
    for patch in spec['patches']:
        rva = _hex(patch['rva'])
        offset = pe.get_offset_from_rva(rva)
        expected = bytes.fromhex(patch['before'])
        if data[offset:offset + len(expected)] != expected:
            raise ValueError(f'Unsupported/modified chrome.dll: original code differs at RVA {rva:#x}')
        if 'assembly' in patch:
            replacement = bytes(assembler.asm(preprocess([patch['assembly']]), addr=rva)[0])
        else:
            replacement = bytes.fromhex(patch['after'])
        if len(replacement) != len(expected):
            raise ValueError(f'Patch length differs at RVA {rva:#x}; refusing to change PE layout')
        patches.append((rva, replacement, 'Canvas'))

    dead_lo = _hex(spec['dead_region']['rva'])
    dead_hi = _hex(spec['dead_region']['end_rva'])
    # font_150_patch.json hooks: 0 = CJK filter, 1 = core-font exception to the seeded random hiding.
    font_hooks = [i for i, wanted in enumerate((include_cjk_font_filter, include_core_font_exception)) if wanted]
    enabled = [('font', bool(font_hooks)), ('sysfont', include_system_font_names),
               ('voice', include_voice_filter)]
    if any(wanted for _, wanted in enabled):
        dead_off = pe.get_offset_from_rva(dead_lo)
        if hashlib.sha256(data[dead_off:dead_off + dead_hi - dead_lo]).hexdigest() != spec['dead_region']['sha256']:
            raise ValueError('Unsupported/modified chrome.dll: the Canvas dead region holds unexpected bytes')
    features = ['Canvas']
    for key, wanted in enabled:
        if not wanted:
            continue
        overrides = {'allow': []} if key == 'font' and not include_core_cjk_allowlist else None
        label, changes = _hook_changes(pe, data, assembler, actual, dead_lo, dead_hi, HOOK_SPECS[key], overrides,
                                       font_hooks if key == 'font' else None)
        patches.extend((rva, blob, label) for rva, blob in changes)
        if key == 'font':
            label = ', '.join(['CJK font filter'] * include_cjk_font_filter +
                              ['core-font exception to random hiding'] * include_core_font_exception)
            label += '' if overrides is None else ' (no core CJK allowlist)'
        features.append(label)

    spans = sorted((rva, rva + len(blob), label) for rva, blob, label in patches)
    for (a_lo, a_hi, a_label), (b_lo, b_hi, b_label) in zip(spans, spans[1:]):
        if b_lo < a_hi:
            raise ValueError(f'Overlapping patches: {a_label} {a_lo:#x}-{a_hi:#x} and {b_label} {b_lo:#x}-{b_hi:#x}')
    changes = [(pe.get_offset_from_rva(rva), blob) for rva, blob, _ in patches]
    pe.close()
    original = bytes(data) if export else None
    for offset, blob in changes:
        data[offset:offset + len(blob)] = blob
    if check_only:
        print(f'Check passed for {spec["version"]} ({", ".join(features)}); nothing was written.')
        return bytes(data)
    recipe = recipe_name(include_cjk_font_filter, include_system_font_names, include_voice_filter,
                         include_core_cjk_allowlist, include_core_font_exception)
    if export:
        patch = export_patch(export, original, data, changes, recipe, actual)
        print(f'Exported {len(patch["changes"])} changes for {actual} ({", ".join(features)}): {export}')
        return bytes(data)
    # Validate everything before creating output; the original engine is only read.
    # 原子构建：临时目录里写完 chrome.dll 和 fp-engine.json 并回读核对后才改名成目标目录。
    write_engine(source, destination, data, changes, recipe, actual)
    print(f'Built independent {spec["version"]} engine ({", ".join(features)}): {destination}')
    print(f'构建清单：{destination / "fp-engine.json"}（配方 {recipe}）')
    print('Build verification passed. Run tests/test_canvas.py, tests/test_font_cjk.py and '
          'tests/test_privacy_engine.py before selecting this engine; browser behavior is not inferred from '
          'patch success.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--destination', type=Path, help='New engine directory (not needed with --check-only or --export-patch)')
    parser.add_argument('--no-cjk-font-filter', action='store_true',
                        help='Do not hide CJK font families (a Canvas-only engine also needs --no-core-font-exception '
                             '--no-system-font-names --no-voice-filter)')
    parser.add_argument('--no-core-font-exception', action='store_true',
                        help="Leave fingerprint-chromium's seeded random hiding of the fonts every Windows ships unchanged")
    parser.add_argument('--no-core-cjk-allowlist', action='store_true',
                        help='Also hide the CJK fonts every Windows ships (previous filter behavior)')
    parser.add_argument('--no-system-font-names', action='store_true',
                        help='Keep the Windows system UI font names (e.g. Microsoft YaHei UI) visible to pages')
    parser.add_argument('--no-voice-filter', action='store_true',
                        help='Keep every installed speech voice visible to pages')
    parser.add_argument('--check-only', action='store_true',
                        help='Run every check and assemble the patches without creating the destination')
    parser.add_argument('--export-patch', type=Path, metavar='FILE',
                        help='Write the default recipe as a patch file for fp-engine.ps1 (data/engine_privacy_150.json) '
                             'instead of building')
    args = parser.parse_args()
    if not (args.destination or args.check_only or args.export_patch):
        parser.error('--destination is required unless --check-only or --export-patch is given')
    build(args.source, args.destination, include_cjk_font_filter=not args.no_cjk_font_filter,
          include_system_font_names=not args.no_system_font_names,
          include_voice_filter=not args.no_voice_filter,
          include_core_cjk_allowlist=not args.no_core_cjk_allowlist,
          include_core_font_exception=not args.no_core_font_exception, check_only=args.check_only,
          export=args.export_patch)
