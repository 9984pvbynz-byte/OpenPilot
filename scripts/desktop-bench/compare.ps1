#requires -Version 7.2
# npm run build, then cargo build --manifest-path scripts/desktop-bench/Cargo.toml --locked --release
# pwsh -NoProfile -File scripts/desktop-bench/compare.ps1
param([ValidateSet('Electron', 'Tauri')] [string]$Worker, [string]$ProfileDir)
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw 'Windows only' }

function New-ProbeProcess([string]$file, [string[]]$arguments) {
    $process = [Diagnostics.Process]::new()
    $info = $process.StartInfo
    $info.FileName = $file
    $info.CreateNoWindow = $true
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    foreach ($item in $arguments) { $info.ArgumentList.Add($item) }
    return $process
}

if ($Worker) {
    # The controller attaches this worker to a private job BEFORE we start the
    # target. Thus even the earliest subprocess inherits membership.
    [Console]::WriteLine('WAIT')
    if ([Console]::ReadLine() -ne 'GO') { throw 'Missing start signal' }
    if ($Worker -eq 'Electron') {
        $probe = New-ProbeProcess "$PSScriptRoot/../../node_modules/electron/dist/electron.exe" @(
            "$PSScriptRoot/electron.cjs", "--user-data-dir=$ProfileDir"
        )
    } else {
        $probe = New-ProbeProcess "$PSScriptRoot/target/release/openpilot-shell-probe.exe" @($ProfileDir)
    }
    $vars = $probe.StartInfo.Environment
    $vars.Clear()
    foreach ($key in 'SystemRoot','SystemDrive','windir','ProgramFiles','ProgramFiles(x86)','ProgramData','ComSpec') {
        $vars[$key] = [Environment]::GetEnvironmentVariable($key)
    }
    foreach ($key in 'APPDATA','LOCALAPPDATA','USERPROFILE','TEMP','TMP') { $vars[$key] = $ProfileDir }
    $probe.StartInfo.RedirectStandardError = $true
    $timer = [Diagnostics.Stopwatch]::StartNew()
    [void]$probe.Start()
    $errorLog = $probe.StandardError.ReadToEndAsync()
    do {
        $signal = $probe.StandardOutput.ReadLine()
        if ($null -eq $signal) {
            $probe.WaitForExit(500) | Out-Null
            throw "$Worker stdout closed before READY, code=$($probe.ExitCode) $($errorLog.Result)"
        }
    } until ($signal -eq 'READY')
    $timer.Stop()
    [Console]::WriteLine("$($probe.Id) $($timer.ElapsedMilliseconds)")
    [void][Console]::ReadLine()
    if ($Worker -eq 'Electron') {
        [IO.File]::WriteAllText((Join-Path $ProfileDir 'stop.probe'), '')
    } else {
        $probe.StandardInput.WriteLine('STOP')
    }
    if (-not $probe.WaitForExit(5000) -or $probe.ExitCode -ne 0) { throw "$Worker did not exit normally" }
    exit 0
}

if (-not ('ProbeJob' -as [type])) {
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class ProbeJob {
    [DllImport("kernel32", SetLastError=true)] static extern SafeFileHandle CreateJobObject(IntPtr attrs, IntPtr name);
    [DllImport("kernel32", SetLastError=true)] static extern bool SetInformationJobObject(SafeFileHandle job, int type, byte[] data, int size);
    [DllImport("kernel32", SetLastError=true)] static extern bool AssignProcessToJobObject(SafeFileHandle job, IntPtr process);
    [DllImport("kernel32", SetLastError=true)] static extern bool QueryInformationJobObject(SafeFileHandle job, int type, [Out] byte[] data, int size, IntPtr returned);
    public static SafeFileHandle Attach(IntPtr process) {
        var job = CreateJobObject(IntPtr.Zero, IntPtr.Zero);
        // JOBOBJECT_EXTENDED_LIMIT_INFORMATION.BasicLimitInformation.LimitFlags
        var limits = new byte[IntPtr.Size == 8 ? 144 : 112];
        BitConverter.GetBytes(0x2000).CopyTo(limits, 16); // KILL_ON_JOB_CLOSE
        if (job.IsInvalid || !SetInformationJobObject(job, 9, limits, limits.Length)
                || !AssignProcessToJobObject(job, process)) {
            var error = new Win32Exception();
            job.Dispose();
            throw error;
        }
        return job;
    }
    public static int[] Members(SafeFileHandle job) {
        var buffer = new byte[8 + 256 * IntPtr.Size];
        if (!QueryInformationJobObject(job, 3, buffer, buffer.Length, IntPtr.Zero)) throw new Win32Exception();
        var ids = new int[BitConverter.ToInt32(buffer, 4)];
        for (int i=0; i<ids.Length; i++) ids[i] = BitConverter.ToInt32(buffer, 8 + i * IntPtr.Size);
        return ids;
    }
}
'@
}

function Measure-Probe([string]$shell, [int]$round) {
    $tempRoot = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath([IO.Path]::GetTempPath()))
    $leaf = "openpilot-probe-$([guid]::NewGuid())"
    $profilePath = Join-Path $tempRoot $leaf
    [void][IO.Directory]::CreateDirectory($profilePath)
    $runner = New-ProbeProcess "$PSHOME/pwsh.exe" @(
        '-NoProfile','-NonInteractive','-File',$PSCommandPath,'-Worker',$shell,'-ProfileDir',$profilePath
    )
    $job = $null
    $started = $false
    try {
        $started = $runner.Start()
        $job = [ProbeJob]::Attach($runner.Handle)
        $waiting = $runner.StandardOutput.ReadLineAsync()
        if (-not $waiting.Wait(5000) -or $waiting.Result -ne 'WAIT') { throw 'Worker not ready' }
        # On Windows the hidden harness can bring its own conhost.exe.
        $baseline = [ProbeJob]::Members($job)
        $runner.StandardInput.WriteLine('GO')
        $ready = $runner.StandardOutput.ReadLineAsync()
        if (-not $ready.Wait(20000) -or $ready.Result -notmatch '^(\d+) (\d+)$') {
            throw "$shell failed to reach the offline home screen in 20 seconds"
        }
        $rootId = [int]$Matches[1]
        $readyMs = [int]$Matches[2]
        Start-Sleep -Milliseconds 1000
        $ids = @([ProbeJob]::Members($job) | Where-Object { $_ -notin $baseline })
        if ($ids -notcontains $rootId) { throw "$shell root disappeared" }
        $bytes = 0L
        $names = foreach ($processId in $ids) {
            $member = [Diagnostics.Process]::GetProcessById($processId)
            try {
                $bytes += $member.PrivateMemorySize64
                $member.ProcessName
            } finally { $member.Dispose() }
        }
        $engine = if ($shell -eq 'Tauri') { 'msedgewebview2' } else { 'electron' }
        if (@($names -eq $engine).Count -lt 2) { throw "$shell missing renderer processes" }
        $after = @([ProbeJob]::Members($job) | Where-Object { $_ -notin $baseline })
        if (Compare-Object $ids $after) { throw "$shell process membership changed during measurement" }
        $runner.StandardInput.WriteLine('STOP')
        if (-not $runner.WaitForExit(7000) -or $runner.ExitCode -ne 0) { throw "$shell worker failed" }
        [pscustomobject]@{
            Round = $round; Shell = $shell; ReadyMs = $readyMs; PrivateMiB = [math]::Round($bytes / 1MB, 2)
            Processes = $ids.Count; Members = ($names | Group-Object | ForEach-Object { "$($_.Name):$($_.Count)" }) -join ','
        }
    } finally {
        if ($job) { $job.Dispose() } elseif ($started -and -not $runner.HasExited) { $runner.Kill() }
        $runner.Dispose()
        $item = Get-Item -LiteralPath $profilePath -Force
        if ($item.Parent.FullName -ne $tempRoot -or $item.Name -ne $leaf -or $item.LinkType) {
            throw 'Unexpected benchmark profile path'
        }
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            try { Remove-Item -LiteralPath $item.FullName -Recurse -Force; break }
            catch { if ($attempt -eq 29) { throw }; Start-Sleep -Milliseconds 100 }
        }
    }
}

$results = foreach ($round in 0..6) {
    # Round zero warms the filesystem cache and is excluded from medians.
    $order = if ($round % 2) { 'Tauri','Electron' } else { 'Electron','Tauri' }
    foreach ($shell in $order) { Measure-Probe $shell $round }
}
$results
foreach ($shell in 'Electron','Tauri') {
    $samples = @($results | Where-Object { $_.Round -gt 0 -and $_.Shell -eq $shell })
    $median = [ordered]@{ Round = 'Median'; Shell = $shell }
    foreach ($metric in 'ReadyMs','PrivateMiB','Processes') {
        $values = $samples.$metric | Sort-Object
        $median[$metric] = ($values[2] + $values[3]) / 2
    }
    [pscustomobject]$median
}
