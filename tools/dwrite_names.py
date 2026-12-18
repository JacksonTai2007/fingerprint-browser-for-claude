"""Read the names DirectWrite gives to the fonts of this Windows (read-only, Windows 10+).

Chromium on Windows resolves names through DirectWrite:
  * CSS font-family: IDWriteFontCollection::FindFamilyName on the system collection, which matches the
    weight/stretch/style (WWS) family names in every locale (e.g. "Franklin Gothic", "맑은 고딕");
  * @font-face local(): IDWriteFontSet::GetMatchingFonts on the PostScript name, then the full name.
system_fonts() lists, for every entry of IDWriteFactory3::GetSystemFontSet (one per face and per
variable-font named instance), its file and these names with their locales. Only plain COM calls
through ctypes; nothing is written.
"""
import ctypes
from ctypes import POINTER, byref, c_int, c_uint32, c_void_p
import uuid

HRESULT = ctypes.c_long
PROPERTIES = {  # DWRITE_FONT_PROPERTY_ID
    'wws': 1,          # WEIGHT_STRETCH_STYLE_FAMILY_NAME
    'typographic': 2,  # TYPOGRAPHIC_FAMILY_NAME
    'full': 4,         # FULL_NAME
    'win32': 5,        # WIN32_FAMILY_NAME
    'postscript': 6,   # POSTSCRIPT_NAME
}
IID_FACTORY3 = '9A1B41C3-D3BB-466A-87FC-FE67556A3B65'
IID_LOCAL_LOADER = 'B2D9F3EC-C9FE-4A11-A2EC-D86208F7C0A2'


class GUID(ctypes.Structure):
    _fields_ = [('d1', ctypes.c_uint32), ('d2', ctypes.c_uint16), ('d3', ctypes.c_uint16),
                ('d4', ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text):
        u = uuid.UUID(text)
        return cls(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))


def _method(obj, slot, restype, *argtypes):
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    function = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtable[slot])
    return lambda *args: function(obj, *args)


def _check(hr, what):
    if hr < 0:
        raise OSError(f'DirectWrite {what} failed: {hr & 0xffffffff:#010x}')


def _release(obj):
    if obj:
        _method(obj, 2, c_uint32)()


def _strings(localized):
    """IDWriteLocalizedStrings -> [(locale, text)]."""
    out = []
    for i in range(_method(localized, 3, c_uint32)()):
        size = c_uint32()
        _check(_method(localized, 5, HRESULT, c_uint32, POINTER(c_uint32))(i, byref(size)), 'GetLocaleNameLength')
        locale = ctypes.create_unicode_buffer(size.value + 1)
        _check(_method(localized, 6, HRESULT, c_uint32, ctypes.c_wchar_p, c_uint32)(i, locale, size.value + 1),
               'GetLocaleName')
        _check(_method(localized, 7, HRESULT, c_uint32, POINTER(c_uint32))(i, byref(size)), 'GetStringLength')
        text = ctypes.create_unicode_buffer(size.value + 1)
        _check(_method(localized, 8, HRESULT, c_uint32, ctypes.c_wchar_p, c_uint32)(i, text, size.value + 1),
               'GetString')
        out.append((locale.value, text.value))
    return out


def _file_path(font_set, index):
    """(path, face index) of a font set entry, or (None, index) if its file has no local path."""
    reference, file, loader, local = c_void_p(), c_void_p(), c_void_p(), c_void_p()
    try:
        _check(_method(font_set, 4, HRESULT, c_uint32, POINTER(c_void_p))(index, byref(reference)),
               'GetFontFaceReference')
        face = _method(reference, 6, c_uint32)()
        _check(_method(reference, 8, HRESULT, POINTER(c_void_p))(byref(file)), 'GetFontFile')
        key, key_size = c_void_p(), c_uint32()
        _check(_method(file, 3, HRESULT, POINTER(c_void_p), POINTER(c_uint32))(byref(key), byref(key_size)),
               'GetReferenceKey')
        _check(_method(file, 4, HRESULT, POINTER(c_void_p))(byref(loader)), 'GetLoader')
        iid = GUID.parse(IID_LOCAL_LOADER)
        if _method(loader, 0, HRESULT, POINTER(GUID), POINTER(c_void_p))(byref(iid), byref(local)) < 0:
            return None, face
        length = c_uint32()
        _check(_method(local, 4, HRESULT, c_void_p, c_uint32, POINTER(c_uint32))(key, key_size, byref(length)),
               'GetFilePathLengthFromKey')
        path = ctypes.create_unicode_buffer(length.value + 1)
        _check(_method(local, 5, HRESULT, c_void_p, c_uint32, ctypes.c_wchar_p, c_uint32)(
            key, key_size, path, length.value + 1), 'GetFilePathFromKey')
        return path.value, face
    finally:
        for obj in (local, loader, file, reference):
            _release(obj)


def system_fonts():
    """One dict per system font set entry: file, index and the PROPERTIES names as [(locale, text)]."""
    dwrite = ctypes.WinDLL('dwrite')
    dwrite.DWriteCreateFactory.restype = HRESULT
    dwrite.DWriteCreateFactory.argtypes = [c_int, POINTER(GUID), POINTER(c_void_p)]
    factory, font_set = c_void_p(), c_void_p()
    _check(dwrite.DWriteCreateFactory(0, byref(GUID.parse(IID_FACTORY3)), byref(factory)), 'DWriteCreateFactory')
    try:
        _check(_method(factory, 35, HRESULT, POINTER(c_void_p))(byref(font_set)), 'GetSystemFontSet')
        rows = []
        for i in range(_method(font_set, 3, c_uint32)()):
            path, face = _file_path(font_set, i)
            row = {'file': path, 'index': face}
            for key, prop in PROPERTIES.items():
                exists, values = c_int(), c_void_p()
                _check(_method(font_set, 9, HRESULT, c_uint32, c_int, POINTER(c_int), POINTER(c_void_p))(
                    i, prop, byref(exists), byref(values)), 'GetPropertyValues')
                row[key] = _strings(values) if exists.value and values.value else []
                _release(values)
            rows.append(row)
        return rows
    finally:
        _release(font_set)
        _release(factory)


if __name__ == '__main__':
    import json
    import sys
    sys.stdout.reconfigure(encoding='utf-8')
    fonts = system_fonts()
    print(json.dumps(fonts[:3], ensure_ascii=False, indent=1))
    print(len(fonts), 'entries;', sum(1 for f in fonts if f['file']), 'with a local path')
