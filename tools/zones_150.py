"""生成 data/timezones.txt：150 内核的 --timezone 实际认可的时区名（区分大小写，每行一个）。

来源：内核里的 Intl.supportedValuesOf('timeZone')，加上 UTC、Etc/UTC、IANA 现行名（内核仍用旧名作规范名，
例如 Asia/Kolkata、Europe/Kyiv）、Etc/GMT±N 和常见 backward 别名（US/Eastern 等）。

每个名字单独启动一次无头内核核对是否生效：--headless=new、全新临时 --user-data-dir、
--proxy-server=http://127.0.0.1:9（死代理）、页面是 data: 网址，不联网。
生效 = 页面的默认时区等于 V8 对这个名字的规范化结果。内核不认识的名字会悄悄回落到本机时区，
所以新增的名字还必须与回落值不同；规范化后恰好是本机时区的别名在本机无法区分，不收（会打印出来）。
GMT 一类（GMT、Etc/GMT、GMT0 等）明确不收：内核把 --timezone=GMT 报成 "+00:00"。

  python tools/zones_150.py --chrome D:\\fp-build\\chromium-privacy-150\\chrome.exe
  python tools/zones_150.py --chrome <内核> --check     只核对，与 data/timezones.txt 不同则失败，不写文件

升级内核后必须重新生成。只读内核文件，不改系统设置。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import html
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'data' / 'timezones.txt'
# 拿到回落值用的名字：不存在的时区
UNKNOWN = 'Fp/No_Such_Zone'
# 必须收进名单的名字（界面默认列表里有 UTC 和 Asia/Kolkata）
REQUIRED = ('UTC', 'Etc/UTC', 'Asia/Kolkata')
# 明确不收：GMT 一类
EXCLUDED = {'GMT', 'GMT0', 'GMT+0', 'GMT-0', 'Greenwich', 'Etc/GMT', 'Etc/GMT0', 'Etc/GMT+0', 'Etc/GMT-0', 'Etc/Greenwich'}
EXTRA = [
    'UTC', 'Etc/UTC',
    # IANA 现行名：内核 / CLDR 的规范名仍是旧写法（Asia/Calcutta、Europe/Kiev 等）
    'Africa/Asmara', 'America/Argentina/Buenos_Aires', 'America/Argentina/Catamarca', 'America/Argentina/Cordoba',
    'America/Argentina/Jujuy', 'America/Argentina/Mendoza', 'America/Atikokan', 'America/Indiana/Indianapolis',
    'America/Kentucky/Louisville', 'America/Nuuk', 'Asia/Ho_Chi_Minh', 'Asia/Kathmandu', 'Asia/Kolkata', 'Asia/Yangon',
    'Atlantic/Faroe', 'Europe/Kyiv', 'Pacific/Chuuk', 'Pacific/Kanton', 'Pacific/Pohnpei',
    # Windows 的“UTC±N”时区对应的名字（注意 Etc/GMT+5 是 UTC-5）
    *[f'Etc/GMT+{n}' for n in range(1, 13)], *[f'Etc/GMT-{n}' for n in range(1, 15)],
    # 常见 backward 别名
    'US/Alaska', 'US/Aleutian', 'US/Arizona', 'US/Central', 'US/East-Indiana', 'US/Eastern', 'US/Hawaii',
    'US/Indiana-Starke', 'US/Michigan', 'US/Mountain', 'US/Pacific', 'US/Samoa',
    'Canada/Atlantic', 'Canada/Central', 'Canada/Eastern', 'Canada/Mountain', 'Canada/Newfoundland', 'Canada/Pacific',
    'Canada/Saskatchewan', 'Canada/Yukon',
    'Australia/ACT', 'Australia/Canberra', 'Australia/LHI', 'Australia/NSW', 'Australia/North', 'Australia/Queensland',
    'Australia/South', 'Australia/Tasmania', 'Australia/Victoria', 'Australia/West',
    'Brazil/Acre', 'Brazil/DeNoronha', 'Brazil/East', 'Brazil/West', 'Chile/Continental', 'Chile/EasterIsland',
    'Mexico/BajaNorte', 'Mexico/BajaSur', 'Mexico/General',
    'America/Montreal', 'America/Fort_Wayne', 'America/Knox_IN', 'America/Atka', 'America/Ensenada', 'America/Virgin',
    'Asia/Chongqing', 'Asia/Chungking', 'Asia/Harbin', 'Asia/Istanbul', 'Asia/Macao', 'Asia/Tel_Aviv', 'Asia/Dacca',
    'Asia/Thimbu', 'Asia/Ulan_Bator', 'Asia/Ashkhabad', 'Asia/Ujung_Pandang', 'Europe/Belfast', 'Europe/Nicosia',
    'Pacific/Samoa', 'Pacific/Yap',
    'Cuba', 'Egypt', 'Eire', 'GB', 'GB-Eire', 'Hongkong', 'Iceland', 'Iran', 'Israel', 'Jamaica', 'Japan', 'Libya',
    'NZ', 'NZ-CHAT', 'Navajo', 'PRC', 'Poland', 'Portugal', 'ROC', 'ROK', 'Singapore', 'Turkey', 'W-SU',
]
PAGE = '''<!doctype html><meta charset="utf-8"><body><script>
const out = { default: null, canonical: null, list: null };
try { out.default = Intl.DateTimeFormat().resolvedOptions().timeZone; } catch (e) {}
try { out.canonical = new Intl.DateTimeFormat('en', { timeZone: __NAME__ }).resolvedOptions().timeZone; } catch (e) {}
if (__LIST__) { try { out.list = Intl.supportedValuesOf('timeZone'); } catch (e) {} }
document.body.textContent = 'FPZONE:' + JSON.stringify(out);
</script></body>'''


def probe(chrome, name, want_list=False, attempts=3):
    """用 --timezone=<name> 启动一次无头内核，返回 { default, canonical, list }。
    同时开几个无头内核时偶尔有一个崩溃退出（0xC0000005，单独重跑正常），没有结果就重跑，最多 attempts 次。"""
    page = PAGE.replace('__NAME__', json.dumps(name)).replace('__LIST__', 'true' if want_list else 'false')
    url = 'data:text/html;charset=utf-8,' + urllib.parse.quote(page)
    for attempt in range(attempts):
        profile = Path(tempfile.mkdtemp(prefix='fp-zones-'))
        try:
            args = [str(chrome), '--headless=new', '--no-first-run', '--no-default-browser-check',
                    '--disable-background-networking', '--disable-component-update', '--disable-sync',
                    '--proxy-server=http://127.0.0.1:9', f'--user-data-dir={profile}', f'--timezone={name}',
                    '--dump-dom', url]
            result = subprocess.run(args, capture_output=True, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
        finally:
            # 浏览器退出后子进程可能还占着文件，稍等再删
            for _ in range(50):
                shutil.rmtree(profile, ignore_errors=True)
                if not profile.exists():
                    break
                time.sleep(0.1)
        text = result.stdout.decode('utf-8', 'replace')
        at = text.find('FPZONE:')
        if at >= 0:
            end = text.find('<', at)
            return json.loads(html.unescape(text[at + len('FPZONE:'):end if end >= 0 else None]))
    raise RuntimeError(f'{name}：内核 {attempts} 次都没有输出结果（最后一次退出码 {result.returncode}）')


def generate(chrome, workers=6):
    """返回 (名单, 不收的名字 {名字: 原因})。"""
    fallback = probe(chrome, UNKNOWN, want_list=True)
    native = fallback.get('list')
    if not fallback.get('default') or not isinstance(native, list) or len(native) < 300:
        raise RuntimeError(f'读不到内核的时区列表：{fallback}')
    native_set = set(native)
    candidates = sorted((native_set | set(EXTRA)) - EXCLUDED)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda n: probe(chrome, n), candidates))
    accepted, rejected = [], {}
    for name, r in zip(candidates, results):
        if r.get('canonical') is None:
            rejected[name] = 'V8 不认识这个名字'
        elif r.get('default') != r['canonical']:
            rejected[name] = f'没有生效：页面时区是 {r.get("default")}，应为 {r["canonical"]}'
        elif name not in native_set and r['default'] == fallback['default']:
            rejected[name] = f'规范化后与本机时区 {fallback["default"]} 相同，本机无法确认是否生效'
        else:
            accepted.append(name)
    missing = [n for n in REQUIRED if n not in accepted]
    if missing:
        raise RuntimeError(f'必须收录的时区没有通过核对：{missing}（{[rejected.get(n) for n in missing]}）')
    return sorted(accepted), rejected, fallback['default'], len(native)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--chrome', type=Path, required=True, help='内核的 chrome.exe 或其所在目录')
    parser.add_argument('--output', type=Path, default=OUTPUT, help='输出文件（默认 data/timezones.txt）')
    parser.add_argument('--check', action='store_true', help='只核对，与输出文件不同则失败')
    parser.add_argument('--workers', type=int, default=6, help='同时运行的无头内核数')
    args = parser.parse_args()
    chrome = args.chrome / 'chrome.exe' if args.chrome.is_dir() else args.chrome
    if not chrome.is_file():
        sys.exit(f'找不到内核：{chrome}')
    zones, rejected, host, native = generate(chrome.resolve(), max(1, args.workers))
    content = ''.join(f'{z}\n' for z in zones)
    print(f'内核自带 {native} 个，回落值（本机时区）{host}；收录 {len(zones)} 个，不收 {len(rejected)} 个：')
    for name, reason in sorted(rejected.items()):
        print(f'  不收 {name}：{reason}')
    if args.check:
        current = args.output.read_text('utf-8') if args.output.is_file() else ''
        if current != content:
            old, new = set(current.split()), set(zones)
            sys.exit(f'{args.output} 与内核不一致：多出 {sorted(old - new)}，缺少 {sorted(new - old)}')
        print(f'核对通过：{args.output} 与内核一致。')
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(content.encode('utf-8'))
    print(f'已写入 {args.output}')


if __name__ == '__main__':
    main()
