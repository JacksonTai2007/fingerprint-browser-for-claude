<#
在本机构建最新内核（chromium-privacy-150），不需要 Python。由 fp-ui.ps1（内核页「安装最新内核」）和 install.ps1 点源使用，
自己不做任何事，只定义函数。

输入是安装目录里的原版内核 chromium\ 和补丁文件 data\engine_privacy_150.json（tools\repair_canvas.py --export-patch 导出：
chrome.dll 每处改动的文件偏移和新字节，加上原文件与结果文件的大小和 SHA-256）。规则与 repair_canvas.py 相同：
- 只认补丁文件里写的那一个 chrome.dll（按 SHA-256）；别的版本、改过的内核一律拒绝，原版内核只读不改。
- 先在 chromium-privacy-150.partial-<进程号> 里复制、打补丁、写构建清单 fp-engine.json，回读核对 chrome.dll 的 SHA-256，
  全部通过后才改名成目标目录：目标目录一出现就是完整的。中途失败删掉临时目录，不留半成品。
- 临时目录里有独占打开的 .lock，改名前才删掉：下次构建时，还带着 .lock 而且能独占打开它的临时目录，就是被强行中断留下的，直接清理；
  正在用的不碰。
#>

function Initialize-FpEngineBuild {
    # 构建时才编译（点源这个文件不花时间）
    if ('FingerprintBrowser.EngineBuild' -as [type]) { return }
    Add-Type -ReferencedAssemblies 'System.Core' -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Threading;

namespace FingerprintBrowser {
    // 一次构建。Start() 在后台线程里跑，State / Percent / Message 供界面轮询；Run() 在当前线程里跑完
    public sealed class EngineBuild {
        const int Chunk = 1 << 22;
        const long Spare = 64L << 20;
        readonly string source, destination, sourceSha256, resultSha256, manifest;
        readonly long[] offsets;
        readonly byte[][] blobs;
        readonly long dllSize;
        long done, total;
        volatile string state = "idle", message = "";
        volatile int percent;
        public string State { get { return state; } }        // idle | running | done | failed
        public string Message { get { return message; } }
        public int Percent { get { return percent; } }
        // 测试用：写完 chrome.dll 之后、回读之前调用，用来模拟写坏或中途出错
        public Action<string> AfterWrite { get; set; }

        // changes 必须按偏移排好序、互不重叠（Read-FpEnginePatch 已核对）
        public EngineBuild(string source, string destination, long dllSize, string sourceSha256, string resultSha256,
                           long[] offsets, byte[][] blobs, string manifest) {
            this.source = source.TrimEnd('\\'); this.destination = destination.TrimEnd('\\'); this.dllSize = dllSize;
            this.sourceSha256 = sourceSha256; this.resultSha256 = resultSha256;
            this.offsets = offsets; this.blobs = blobs; this.manifest = manifest;
        }

        public void Start() {
            state = "running";
            var t = new Thread(Run);
            t.IsBackground = true;
            t.Start();
        }

        public void Run() {
            state = "running";
            percent = 0;
            string partial = destination + ".partial-" + System.Diagnostics.Process.GetCurrentProcess().Id;
            FileStream guard = null;
            bool created = false;
            try {
                if (Directory.Exists(destination) || File.Exists(destination)) throw new IOException("目标目录已经存在，不会覆盖：" + destination);
                RemoveStale();
                var files = new List<string>(Directory.GetFiles(source, "*", SearchOption.AllDirectories));
                // debug.log 是内核运行时写的日志；fp-engine.json 由这里重写
                files.RemoveAll(f => IsTop(f, "debug.log") || IsTop(f, "fp-engine.json"));
                long size = 0;
                foreach (var f in files) size += new FileInfo(f).Length;
                total = size + dllSize;   // 复制一遍，再回读一遍 chrome.dll
                var drive = new DriveInfo(Path.GetPathRoot(Path.GetFullPath(destination)));
                if (drive.AvailableFreeSpace < size + Spare) {
                    throw new IOException(string.Format("磁盘空间不够：需要约 {0} MB，{1} 只剩 {2} MB", (size + Spare) >> 20, drive.Name, drive.AvailableFreeSpace >> 20));
                }
                Directory.CreateDirectory(partial);
                created = true;
                guard = new FileStream(Path.Combine(partial, ".lock"), FileMode.CreateNew, FileAccess.Write, FileShare.None);
                foreach (var d in Directory.GetDirectories(source, "*", SearchOption.AllDirectories)) Directory.CreateDirectory(partial + d.Substring(source.Length));
                foreach (var f in files) {
                    string target = partial + f.Substring(source.Length);
                    if (IsTop(f, "chrome.dll")) {
                        string sha = CopyPatched(f, target);
                        if (sha != sourceSha256) throw new InvalidDataException("原版内核的 chrome.dll 不是补丁对应的那一个（SHA-256 不同）：可能是别的版本，或者已经改过");
                    } else CopyFile(f, target);
                    File.SetLastWriteTimeUtc(target, File.GetLastWriteTimeUtc(f));
                }
                File.WriteAllText(Path.Combine(partial, "fp-engine.json"), manifest, new UTF8Encoding(false));
                if (AfterWrite != null) AfterWrite(partial);
                if (HashFile(Path.Combine(partial, "chrome.dll")) != resultSha256) throw new InvalidDataException("写出的 chrome.dll 核对不通过（SHA-256 不同）");
                guard.Dispose();
                guard = null;
                File.Delete(Path.Combine(partial, ".lock"));
                MoveDirectory(partial, destination);
                percent = 100;
                message = "";
                state = "done";
            } catch (Exception e) {
                if (guard != null) { try { guard.Dispose(); } catch { } }
                if (created) Remove(partial);
                message = e.Message;
                state = "failed";
            }
        }

        bool IsTop(string file, string name) { return string.Equals(file, source + "\\" + name, StringComparison.OrdinalIgnoreCase); }

        void Progress(int bytes) {
            done += bytes;
            // 改名成功后才到 100
            percent = total <= 0 ? 0 : (int)Math.Min(99, done * 100 / total);
        }

        void CopyFile(string from, string to) {
            var buf = new byte[Chunk];
            using (var r = new FileStream(from, FileMode.Open, FileAccess.Read, FileShare.Read, 1, FileOptions.SequentialScan))
            using (var w = new FileStream(to, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1)) {
                int n;
                while ((n = r.Read(buf, 0, buf.Length)) > 0) { w.Write(buf, 0, n); Progress(n); }
            }
        }

        // 边读边算原文件的 SHA-256，改动落在这一块里的部分换成新字节后写出
        string CopyPatched(string from, string to) {
            var buf = new byte[Chunk];
            using (var sha = new SHA256Cng())
            using (var r = new FileStream(from, FileMode.Open, FileAccess.Read, FileShare.Read, 1, FileOptions.SequentialScan))
            using (var w = new FileStream(to, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1)) {
                if (r.Length != dllSize) throw new InvalidDataException("原版内核的 chrome.dll 大小不对：可能是别的版本");
                long at = 0;
                int first = 0, n;
                while ((n = r.Read(buf, 0, buf.Length)) > 0) {
                    sha.TransformBlock(buf, 0, n, null, 0);
                    for (int i = first; i < offsets.Length && offsets[i] < at + n; i++) {
                        long lo = Math.Max(offsets[i], at), hi = Math.Min(offsets[i] + blobs[i].Length, at + n);
                        if (hi > lo) Buffer.BlockCopy(blobs[i], (int)(lo - offsets[i]), buf, (int)(lo - at), (int)(hi - lo));
                        if (offsets[i] + blobs[i].Length <= at + n) first = i + 1;
                    }
                    w.Write(buf, 0, n);
                    at += n;
                    Progress(n);
                }
                sha.TransformFinalBlock(buf, 0, 0);
                w.Flush(true);
                return Hex(sha.Hash);
            }
        }

        string HashFile(string file) {
            var buf = new byte[Chunk];
            using (var sha = new SHA256Cng())
            using (var r = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.Read, 1, FileOptions.SequentialScan)) {
                int n;
                while ((n = r.Read(buf, 0, buf.Length)) > 0) { sha.TransformBlock(buf, 0, n, null, 0); Progress(n); }
                sha.TransformFinalBlock(buf, 0, 0);
                return Hex(sha.Hash);
            }
        }

        static string Hex(byte[] b) { return BitConverter.ToString(b).Replace("-", "").ToLowerInvariant(); }

        // 杀毒软件可能还在扫描刚写完的文件：改名被挡住时等一会儿再试
        static void MoveDirectory(string from, string to) {
            for (int i = 0; ; i++) {
                try { Directory.Move(from, to); return; }
                catch (IOException) { if (i >= 40 || Directory.Exists(to)) throw; }
                catch (UnauthorizedAccessException) { if (i >= 40) throw; }
                Thread.Sleep(250);
            }
        }

        static void Remove(string dir) {
            for (int i = 0; i < 20; i++) {
                try { if (Directory.Exists(dir)) Directory.Delete(dir, true); return; } catch { Thread.Sleep(250); }
            }
        }

        // 以前被强行中断的构建留下的临时目录：.lock 能独占打开（或删掉）说明没有构建在用它。没有 .lock 的不是这里建的，不碰
        void RemoveStale() {
            string parent = Path.GetDirectoryName(destination);
            foreach (var dir in Directory.GetDirectories(parent, Path.GetFileName(destination) + ".partial-*")) {
                string lockFile = Path.Combine(dir, ".lock");
                if (!File.Exists(lockFile)) continue;
                try { using (new FileStream(lockFile, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { } } catch { continue; }
                Remove(dir);
            }
        }
    }
}
'@
}

function Read-FpEnginePatch([string]$File) {
    # 读补丁文件并核对结构；读不了或内容不对时抛异常。返回 { Id; Recipe; SourceVersion; Size; SourceSha256; ResultSha256; Offsets; Blobs }
    try { $p = Get-Content -LiteralPath $File -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json }
    catch { throw (New-Object System.Exception "内核补丁文件读不了：$File") }
    $isSha = { param($v) $v -is [string] -and $v -cmatch '^[0-9a-f]{64}\z' }
    $ok = $p -is [System.Management.Automation.PSCustomObject] -and $p.schema -eq 1 -and $p.id -is [string] -and $p.recipe -is [string] -and
        $p.sourceVersion -is [string] -and ($p.chromeDllSize -is [int] -or $p.chromeDllSize -is [long]) -and
        (& $isSha $p.sourceSha256) -and (& $isSha $p.resultSha256) -and @($p.changes).Count -gt 0
    $offsets = New-Object 'System.Collections.Generic.List[long]'
    $blobs = New-Object 'System.Collections.Generic.List[byte[]]'
    $end = [long]0
    foreach ($c in @($p.changes)) {
        # 按偏移排好序、互不重叠、不超出文件：等长改写，不改变文件大小
        if (-not $ok -or ($c.offset -isnot [int] -and $c.offset -isnot [long]) -or $c.bytes -isnot [string] -or
            $c.bytes -cnotmatch '^([0-9a-f]{2})+\z' -or [long]$c.offset -lt $end) { $ok = $false; break }
        $blob = New-Object byte[] ($c.bytes.Length / 2)
        for ($i = 0; $i -lt $blob.Length; $i++) { $blob[$i] = [Convert]::ToByte($c.bytes.Substring(2 * $i, 2), 16) }
        $end = [long]$c.offset + $blob.Length
        $offsets.Add([long]$c.offset)
        $blobs.Add($blob)
    }
    if (-not $ok -or $end -gt [long]$p.chromeDllSize) { throw (New-Object System.Exception "内核补丁文件内容不对：$File") }
    return [pscustomobject]@{
        Id = $p.id; Recipe = $p.recipe; SourceVersion = $p.sourceVersion; Size = [long]$p.chromeDllSize
        SourceSha256 = $p.sourceSha256; ResultSha256 = $p.resultSha256; Offsets = $offsets.ToArray(); Blobs = $blobs.ToArray()
    }
}

function Get-FpEngineBuildBlock([string]$InstallRoot, [string]$Source = (Join-Path $InstallRoot 'chromium')) {
    # 安装目录能不能在本机构建最新内核：能构建返回 ''，否则返回原因。只看文件在不在和大小（很快），SHA-256 在构建时核对。
    # -Source：原版内核目录，默认是安装目录的 chromium 子目录（packaging\build.ps1 用别处的原版内核）。
    $patchFile = Join-Path $InstallRoot 'data\engine_privacy_150.json'
    try { $patch = Read-FpEnginePatch $patchFile } catch { return $_.Exception.Message }
    $destination = Join-Path $InstallRoot $patch.Id
    if (Test-Path -LiteralPath (Join-Path $destination 'chrome.exe') -PathType Leaf) { return '最新内核已经装好了' }
    if (Test-Path -LiteralPath $destination) { return "目录 $($patch.Id) 已经存在但不完整（可能是安装被中断了）：请重新运行安装程序，或把这个目录移走后再试" }
    $dll = Join-Path $Source 'chrome.dll'
    if (-not (Test-Path -LiteralPath (Join-Path $Source 'chrome.exe') -PathType Leaf) -or -not (Test-Path -LiteralPath $dll -PathType Leaf)) {
        return '安装目录里没有原版内核（chromium 子目录），不能在本机构建：请运行安装程序，它自带最新内核'
    }
    if ((Get-Item -LiteralPath $dll).Length -ne $patch.Size) { return "原版内核不是 $($patch.SourceVersion)，不能在本机构建：请运行安装程序，它自带最新内核" }
    return ''
}

function New-FpEngineBuild([string]$InstallRoot, [string]$Source = (Join-Path $InstallRoot 'chromium')) {
    # 准备一次构建（还没开始）：检查不通过时抛异常。调用方用 Start() 放到后台，或用 Run() 等它跑完，再看 State / Message。
    $why = Get-FpEngineBuildBlock $InstallRoot $Source
    if ($why) { throw (New-Object System.Exception $why) }
    $patch = Read-FpEnginePatch (Join-Path $InstallRoot 'data\engine_privacy_150.json')
    # 与 repair_canvas.py 写的清单相同的键；启动器核对 id、配方和 chrome.dll 大小（fp.ps1 Get-FpEngineCheck）
    $manifest = [ordered]@{
        schema = 1; id = $patch.Id; recipe = $patch.Recipe; sourceVersion = $patch.SourceVersion; chromeDllSize = $patch.Size
        builtAt = (Get-Date).ToString("yyyy-MM-dd'T'HH:mm:sszzz", [Globalization.CultureInfo]::InvariantCulture)
    }
    $text = (ConvertTo-Json -InputObject $manifest) + "`n"
    Initialize-FpEngineBuild
    return New-Object FingerprintBrowser.EngineBuild -ArgumentList @(
        $Source, (Join-Path $InstallRoot $patch.Id), $patch.Size, $patch.SourceSha256, $patch.ResultSha256,
        [long[]]$patch.Offsets, [byte[][]]$patch.Blobs, $text)
}
