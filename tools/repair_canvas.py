"""Build an independent Canvas hotfix for fingerprint-chromium 150.0.7871.186 x64.

Requires pefile and keystone-engine. Never changes the source engine or profiles.
"""
import argparse
import json
from pathlib import Path
import shutil

import keystone
import pefile


HERE = Path(__file__).resolve().parent


def build(source, destination):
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
    print(f'Built independent {spec["version"]} Canvas engine: {destination}')
    print('Build verification passed. Run tests/test_canvas.py before selecting this engine; browser behavior is not inferred from patch success.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--destination',type=Path,required=True)
    args=parser.parse_args()
    build(args.source,args.destination)
