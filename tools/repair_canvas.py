"""Build an independent Canvas + CJK font-hiding hotfix for fingerprint-chromium 150.0.7871.186 x64.

Requires pefile and keystone-engine. Never changes the source engine or profiles.
"""
import argparse
import json
from pathlib import Path
import shutil

import keystone
import pefile


HERE = Path(__file__).resolve().parent


def _collect_cjk_font_changes(pe, data, assembler, actual_version):
    spec = json.loads((HERE / 'font_150_patch.json').read_text('utf-8'))
    if actual_version != spec['version'] or len(data) != spec['dll_size']:
        raise ValueError('CJK font patch spec does not match chrome.dll version/size')

    hook = spec['hook']
    hook_rva = int(hook['rva'], 16)
    hook_off = pe.get_offset_from_rva(hook_rva)
    hook_expected = bytes.fromhex(hook['before'])
    if data[hook_off:hook_off + len(hook_expected)] != hook_expected:
        raise ValueError(f'Unsupported/modified chrome.dll: original code differs at RVA {hook_rva:#x}')

    cave = spec['code_cave']
    code_rva = int(cave['rva'], 16)
    code_end_rva = int(cave['end_rva'], 16)
    code_cap = code_end_rva - code_rva
    code_off = pe.get_offset_from_rva(code_rva)

    rdata = spec['rdata_cave']
    rdata_rva = int(rdata['rva'], 16)
    rdata_end_rva = int(rdata['end_rva'], 16)
    rdata_cap = rdata_end_rva - rdata_rva
    rdata_off = pe.get_offset_from_rva(rdata_rva)

    assembly = '\n'.join(
        line for line in (HERE / cave['assembly']).read_text('utf-8').splitlines()
        if not line.lstrip().startswith(';')
    )
    code_bytes = bytearray(assembler.asm(assembly, addr=code_rva)[0])
    placeholder = bytes.fromhex('4c8d0500000000')  # lea r8, [rip + 0]
    ph_idx = code_bytes.find(placeholder)
    if ph_idx < 0:
        raise ValueError('CJK font filter assembly missing lea r8, [rip + 0] placeholder')
    disp = rdata_rva - (code_rva + ph_idx + 7)
    code_bytes[ph_idx + 3:ph_idx + 7] = disp.to_bytes(4, 'little', signed=True)

    t1_cap = code_cap - len(code_bytes)
    t1_bytes = bytearray()
    t2_bytes = bytearray()
    for token in spec['tokens']:
        norm = token.lower().encode('ascii') + b'\x00'
        if len(t1_bytes) + len(norm) + 1 <= t1_cap:
            t1_bytes.extend(norm)
        elif len(t2_bytes) + len(norm) + 1 <= rdata_cap:
            t2_bytes.extend(norm)
        else:
            raise ValueError(f'CJK font token table exceeded slack capacity at token {token!r}')
    t1_bytes.append(0)
    t2_bytes.append(0)

    code_payload = bytes(code_bytes) + bytes(t1_bytes)
    rdata_payload = bytes(t2_bytes)

    expected_code_fill = bytes([cave['expected_fill']]) * len(code_payload)
    if data[code_off:code_off + len(code_payload)] != expected_code_fill:
        raise ValueError(f'Unexpected non-padding bytes in .text slack at RVA {code_rva:#x}')
    expected_rdata_fill = bytes([rdata['expected_fill']]) * len(rdata_payload)
    if data[rdata_off:rdata_off + len(rdata_payload)] != expected_rdata_fill:
        raise ValueError(f'Unexpected non-padding bytes in .rdata slack at RVA {rdata_rva:#x}')

    hook_asm = f'jmp {code_rva:#x}\n' + '\n'.join(['nop'] * (len(hook_expected) - 5))
    hook_replacement = bytes(assembler.asm(hook_asm, addr=hook_rva)[0])
    if len(hook_replacement) != len(hook_expected):
        raise ValueError(f'Hook length differs at RVA {hook_rva:#x}')

    return [
        (hook_off, hook_replacement),
        (code_off, code_payload),
        (rdata_off, rdata_payload),
    ]


def build(source, destination, include_cjk_font_filter=True):
    source=source.resolve(strict=True)
    destination=destination.resolve()
    if destination==source or destination.is_relative_to(source):
        raise ValueError('Destination must be outside the original engine directory')
    if destination.exists():
        raise FileExistsError(f'Refusing to overwrite {destination}')
    if not (source/'chrome.exe').is_file():
        raise FileNotFoundError(source/'chrome.exe')
    spec=json.loads((HERE/'canvas_150_patch.json').read_text('utf-8'))
    data=bytearray((source/'chrome.dll').read_bytes())
    if len(data)!=spec['dll_size']:
        raise ValueError('Unsupported chrome.dll size; only the documented 150 x64 build is supported')
    pe=pefile.PE(data=data,fast_load=True)
    if pe.FILE_HEADER.Machine!=spec['machine'] or pe.OPTIONAL_HEADER.DATA_DIRECTORY[4].Size:
        raise ValueError('Unsupported PE architecture or signed binary; no signature checks are disabled')
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
    version=pe.VS_FIXEDFILEINFO[0]
    actual='.'.join(map(str,[version.FileVersionMS>>16,version.FileVersionMS&65535,
                              version.FileVersionLS>>16,version.FileVersionLS&65535]))
    if actual!=spec['version']:
        raise ValueError(f'Unsupported chrome.dll version: {actual}')
    assembler=keystone.Ks(keystone.KS_ARCH_X86,keystone.KS_MODE_64)
    changes=[]
    for patch in spec['patches']:
        rva=int(patch['rva'],16)
        offset=pe.get_offset_from_rva(rva)
        expected=bytes.fromhex(patch['before'])
        if data[offset:offset+len(expected)]!=expected:
            raise ValueError(f'Unsupported/modified chrome.dll: original code differs at RVA {rva:#x}')
        if 'assembly' in patch:
            # Keystone accepts assembler statements, not NASM-style comment lines.
            assembly='\n'.join(line for line in (HERE/patch['assembly']).read_text('utf-8').splitlines()
                               if not line.lstrip().startswith(';'))
            replacement=bytes(assembler.asm(assembly,addr=rva)[0])
        else:
            replacement=bytes.fromhex(patch['after'])
        if len(replacement)!=len(expected):
            raise ValueError(f'Patch length differs at RVA {rva:#x}; refusing to change PE layout')
        changes.append((offset,replacement))
    if include_cjk_font_filter:
        changes.extend(_collect_cjk_font_changes(pe, data, assembler, actual))
    pe.close()
    for offset,replacement in changes:
        data[offset:offset+len(replacement)]=replacement
    # Validate everything before creating output; original engine is only read.
    shutil.copytree(source,destination)
    (destination/'chrome.dll').write_bytes(data)
    with (destination/'chrome.dll').open('rb') as stream:
        for offset,replacement in changes:
            stream.seek(offset)
            if stream.read(len(replacement))!=replacement:
                raise OSError('Patched bytes were not written correctly')
    features = 'Canvas + CJK font filter' if include_cjk_font_filter else 'Canvas'
    print(f'Built independent {spec["version"]} ({features}) engine: {destination}')
    print('Build verification passed. Run tests/test_canvas.py and tests/test_font_cjk.py before selecting this engine; browser behavior is not inferred from patch success.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--destination',type=Path,required=True)
    parser.add_argument('--no-cjk-font-filter',action='store_true',
                        help='Only apply Canvas hotfix without hiding named CJK fonts')
    args=parser.parse_args()
    build(args.source,args.destination,include_cjk_font_filter=not args.no_cjk_font_filter)
