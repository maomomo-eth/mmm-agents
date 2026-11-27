# Windows PowerShell 5.1 兼容；路径通过环境变量传入，避免 cmd 引号转义。
param([ValidateSet('Check', 'Validate', 'Apply', 'Environment')][string]$Mode = 'Check')
$ErrorActionPreference = 'Stop'

# 按每个父目录的 NTFS 属性比较路径段，不能把同级 Repo 与 repo 混为一谈。
# 信息类 71：https://learn.microsoft.com/windows-hardware/drivers/ddi/ntifs/nf-ntifs-ntqueryinformationfile
function Initialize-PathCaseApi {
    if ('AgentPathCaseNative' -as [type]) { return }
    $definition = @'
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

public static class AgentPathCaseNative {
    [StructLayout(LayoutKind.Sequential)]
    private struct IO_STATUS_BLOCK {
        public IntPtr Status;
        public UIntPtr Information;
    }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern SafeFileHandle CreateFileW(string path, uint access, uint share,
        IntPtr security, uint disposition, uint flags, IntPtr template);
    [DllImport("ntdll.dll", ExactSpelling = true)]
    private static extern int NtQueryInformationFile(SafeFileHandle handle,
        out IO_STATUS_BLOCK status, out uint flags, uint length, int informationClass);

    public static int Query(string path) {
        // FILE_READ_ATTRIBUTES；共享读写删除；OPEN_EXISTING；FILE_FLAG_BACKUP_SEMANTICS。
        using (SafeFileHandle handle = CreateFileW(path, 0x80, 7, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero)) {
            if (handle.IsInvalid) return -1;
            IO_STATUS_BLOCK status;
            uint flags;
            int result = NtQueryInformationFile(handle, out status, out flags, 4, 71);
            if (result != 0) return -1;
            return (flags & 0x1) != 0 ? 1 : 0;
        }
    }
}
'@
    Add-Type -TypeDefinition $definition -ErrorAction Stop
}

function Remove-TrailingDirectorySeparator([string]$Path) {
    $root = [IO.Path]::GetPathRoot($Path)
    while ($Path.Length -gt $root.Length -and $Path.EndsWith('\')) { $Path = $Path.Substring(0, $Path.Length - 1) }
    return $Path
}

function Test-PathCaseSensitive([string]$Path, [bool]$RequireKnownCase = $false) {
    # 仅查询属性；边界检查在未知时精确比较，冲突检查则拒绝不确定的部署。
    try {
        Initialize-PathCaseApi
        $cursor = [IO.Path]::GetFullPath($Path)
        while ($true) {
            $entry = Get-Item -LiteralPath $cursor -Force -ErrorAction SilentlyContinue
            if ($entry -and $entry.PSIsContainer) {
                $flags = [AgentPathCaseNative]::Query($cursor)
                if ($flags -lt 0) {
                    if ($RequireKnownCase) { throw "无法查询目录大小写属性：$cursor" }
                    return $true
                }
                return $flags -eq 1
            }
            $parent = [IO.Path]::GetDirectoryName((Remove-TrailingDirectorySeparator $cursor))
            if ([string]::IsNullOrEmpty($parent) -or $parent -ceq $cursor) {
                if ($RequireKnownCase) { throw "无法定位目录以查询大小写属性：$Path" }
                return $true
            }
            $cursor = $parent
        }
    } catch {
        if ($RequireKnownCase) { throw }
        return $true
    }
}

function Test-RepoPath([string]$Path, [string]$Root, [bool]$AllowEqual = $false, [bool]$RequireKnownCase = $false) {
    try {
        $full = [IO.Path]::GetFullPath($Path)
        $rootFull = [IO.Path]::GetFullPath($Root)
        $volume = [IO.Path]::GetPathRoot($full)
        $rootVolume = [IO.Path]::GetPathRoot($rootFull)
        if (-not (Remove-TrailingDirectorySeparator $volume).Equals((Remove-TrailingDirectorySeparator $rootVolume), [StringComparison]::OrdinalIgnoreCase)) { return $false }
        $parts = @($full.Substring([Math]::Min($volume.Length, $full.Length)).Split([char[]]'\', [StringSplitOptions]::RemoveEmptyEntries))
        $rootParts = @($rootFull.Substring([Math]::Min($rootVolume.Length, $rootFull.Length)).Split([char[]]'\', [StringSplitOptions]::RemoveEmptyEntries))
        if ($parts.Count -lt $rootParts.Count -or ($parts.Count -eq $rootParts.Count -and -not $AllowEqual)) { return $false }
        $parent = $rootVolume
        for ($i = 0; $i -lt $rootParts.Count; $i++) {
            # 相同拼写无需查询；仅大小写有差异时才依赖目录属性。
            if (-not $parts[$i].Equals($rootParts[$i], [StringComparison]::Ordinal)) {
                if (-not $parts[$i].Equals($rootParts[$i], [StringComparison]::OrdinalIgnoreCase)) { return $false }
                $comparison = [StringComparison]::OrdinalIgnoreCase
                if (Test-PathCaseSensitive $parent $RequireKnownCase) { $comparison = [StringComparison]::Ordinal }
                if (-not $parts[$i].Equals($rootParts[$i], $comparison)) { return $false }
            }
            $parent = [IO.Path]::Combine($parent, $rootParts[$i])
        }
        return $true
    } catch {
        if ($RequireKnownCase) { throw }
        return $false
    }
}

function Test-RepoImport([string]$Line, [string]$Root) {
    if (-not $Line.StartsWith('@', [StringComparison]::Ordinal)) { return $false }
    $path = $Line.Substring(1)
    # 只处理原有的绝对路径引入，不能把用户的相对引入误当成本仓库内容。
    if (-not ($path -match '^[A-Za-z]:[\\/]' -or $path.StartsWith('\\', [StringComparison]::Ordinal))) { return $false }
    return Test-RepoPath $path $Root
}

function Normalize-ReparsePath([string]$Path) {
    $value = $Path.Replace('/', '\')
    if ($value.StartsWith('\\?\UNC\', [StringComparison]::OrdinalIgnoreCase)) { return '\\' + $value.Substring(8) }
    if ($value.StartsWith('\??\UNC\', [StringComparison]::OrdinalIgnoreCase)) { return '\\' + $value.Substring(8) }
    if ($value.StartsWith('\\?\') -or $value.StartsWith('\??\')) { return $value.Substring(4) }
    return $value
}

function Get-RepoRelativePath([string]$Path, [string]$AllowedRoot, [bool]$AllowLogicalRoot = $false) {
    $value = Normalize-ReparsePath $Path
    $roots = @($AllowedRoot)
    if ($AllowLogicalRoot) { $roots += [IO.Path]::GetFullPath($env:REPO_PATH) }
    foreach ($rootPath in $roots) {
        $base = (Remove-TrailingDirectorySeparator $rootPath)
        $prefix = if ($base.EndsWith('\')) { $base } else { $base + '\' }
        # 除了物理边界，还要求未经折叠的绝对路径前缀就在根下，保留后续 .. 的逐段检查。
        if (Test-RepoPath $value $rootPath $true) {
            if ($value.Equals($base, [StringComparison]::OrdinalIgnoreCase)) { return '' }
            if ($value.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
                return $value.Substring($prefix.Length)
            }
        }
    }
    throw "profile 链接跳转位于仓库外：$Path"
}

function Resolve-RepoPathBounded([string]$Path, [string]$AllowedRoot, [bool]$AllowDirectory, [int]$Depth = 0) {
    $cursor = [IO.Path]::GetFullPath($AllowedRoot)
    $pending = Get-RepoRelativePath $Path $AllowedRoot $true
    $jumps = $Depth
    while (-not [string]::IsNullOrEmpty($pending)) {
        $separator = $pending.IndexOf('\')
        if ($separator -lt 0) { $part = $pending; $pending = '' }
        else { $part = $pending.Substring(0, $separator); $pending = $pending.Substring($separator + 1) }
        if ($part -eq '' -or $part -eq '.') { continue }
        if ($part -eq '..') {
            $cursor = [IO.Path]::GetDirectoryName((Remove-TrailingDirectorySeparator $cursor))
            if ([string]::IsNullOrEmpty($cursor)) { throw 'profile 越出仓库根' }
        } else { $cursor = [IO.Path]::Combine($cursor, $part) }
        if (-not (Test-RepoPath $cursor $AllowedRoot $true)) { throw "profile 祖先目录位于仓库外：$cursor" }
        $entry = Get-Item -LiteralPath $cursor -Force -ErrorAction SilentlyContinue
        if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            $jumps++
            if ($jumps -gt 40) { throw "profile 链接循环或超过 40 跳：$cursor" }
            $links = @($entry.Target)
            if ($links.Count -ne 1 -or [string]::IsNullOrEmpty($links[0])) { throw "无法解析 profile 链接：$cursor" }
            $next = Normalize-ReparsePath ([string]$links[0])
            $physicalParent = [IO.Path]::GetDirectoryName($cursor)
            if ($next.StartsWith('\') -and -not $next.StartsWith('\\')) {
                $next = Join-Path ([IO.Path]::GetPathRoot($physicalParent)) $next.TrimStart('\')
            }
            if ([IO.Path]::IsPathRooted($next)) {
                if (-not (Test-RepoPath $next $AllowedRoot $true)) { throw "profile 链接跳转位于仓库外：$next" }
                $next = Get-RepoRelativePath $next $AllowedRoot
                $cursor = [IO.Path]::GetFullPath($AllowedRoot)
            } else { $cursor = $physicalParent }
            if ($pending -ne '') { $next = $next + '\' + $pending }
            $pending = $next
        } elseif ($entry -and -not $entry.PSIsContainer -and $pending -ne '') {
            throw "profile 祖先不是目录：$cursor"
        }
    }
    $leaf = Get-Item -LiteralPath $cursor -Force -ErrorAction Stop
    if ($AllowDirectory -and -not $leaf.PSIsContainer) { throw "profile 父目录不是目录：$cursor" }
    if (-not $AllowDirectory -and $leaf.PSIsContainer) { throw "profile 必须为普通文件：$cursor" }
    return $cursor
}

# 普通父目录不计入跳数；仅链接跳转受 40 次限制。
# AllowDirectory 仅供仓库及祖先目录解析，profile/AGENTS 终点禁止目录。
function Resolve-PhysicalFile([string]$Path, [int]$Depth = 0, [bool]$AllowDirectory = $false, [string]$AllowedRoot = '') {
    if ($AllowedRoot -ne '') { return Resolve-RepoPathBounded $Path $AllowedRoot $AllowDirectory $Depth }
    if ($Depth -gt 40) { throw "链接循环或层数过多：$Path" }
    $full = [IO.Path]::GetFullPath($Path)
    $item = Get-Item -LiteralPath $full -Force -ErrorAction Stop
    $isDirectory = $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::Directory)
    if ($isDirectory -and -not $AllowDirectory) { throw "配置终点不能是目录或目录链接：$full" }
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        $links = @($item.Target)
        if ($links.Count -ne 1 -or [string]::IsNullOrEmpty($links[0])) {
            throw "无法解析重解析点：$full -> $($item.Target)"
        }
        $next = [string]$links[0]
        if ($next.StartsWith('\\?\UNC\')) { $next = '\\' + $next.Substring(8) }
        elseif ($next.StartsWith('\??\UNC\')) { $next = '\\' + $next.Substring(8) }
        elseif ($next.StartsWith('\\?\')) { $next = $next.Substring(4) }
        elseif ($next.StartsWith('\??\')) { $next = $next.Substring(4) }
        # 只有相对目标需要物理父目录；根级绝对跳转不能递归解析空路径。
        $rootRelative = $next.StartsWith('\') -and -not $next.StartsWith('\\')
        if ($rootRelative -or -not [IO.Path]::IsPathRooted($next)) {
            $parentPath = [IO.Path]::GetDirectoryName((Remove-TrailingDirectorySeparator $full))
            if ([string]::IsNullOrEmpty($parentPath)) { $physicalParent = $full }
            else { $physicalParent = Resolve-PhysicalFile $parentPath $Depth $true }
            if ($rootRelative) {
                $next = Join-Path ([IO.Path]::GetPathRoot($physicalParent)) $next.TrimStart('\')
            } else {
                $next = Join-Path $physicalParent $next
            }
        }
        return Resolve-PhysicalFile $next ($Depth + 1) $AllowDirectory
    }
    $root = [IO.Path]::GetPathRoot($full)
    if ((Remove-TrailingDirectorySeparator $full) -ceq (Remove-TrailingDirectorySeparator $root)) { return $full }
    $parent = [IO.Path]::GetDirectoryName((Remove-TrailingDirectorySeparator $full))
    if ($parent -and $parent -ne $full) {
        $physicalParent = Resolve-PhysicalFile $parent $Depth $true
        return [IO.Path]::Combine($physicalParent, $item.Name)
    }
    return $full
}

# 尚未创建的目录也要展开最长已存在前缀中的 Junction/符号链接。
function Resolve-PlannedPath([string]$Path) {
    $cursor = [IO.Path]::GetFullPath($Path)
    $remaining = New-Object 'System.Collections.Generic.List[string]'
    while ($true) {
        $entry = Get-Item -LiteralPath $cursor -Force -ErrorAction SilentlyContinue
        if ($entry) {
            if (-not $entry.PSIsContainer) { throw "目录路径或已有祖先不是目录：$cursor" }
            $physical = Resolve-PhysicalFile $cursor 0 $true
            $physicalEntry = Get-Item -LiteralPath $physical -Force -ErrorAction Stop
            if (-not $physicalEntry.PSIsContainer) { throw "目录链接的真实目标不是目录：$physical" }
            foreach ($part in $remaining) { $physical = [IO.Path]::Combine($physical, $part) }
            return [IO.Path]::GetFullPath($physical)
        }
        $parent = [IO.Path]::GetDirectoryName((Remove-TrailingDirectorySeparator $cursor))
        if ([string]::IsNullOrEmpty($parent) -or $parent -eq $cursor) {
            throw "无法解析目录的已存在前缀：$Path"
        }
        $remaining.Insert(0, [IO.Path]::GetFileName((Remove-TrailingDirectorySeparator $cursor)))
        $cursor = $parent
    }
}

# 原始相对路径逐级检查，目录祖先一旦越界就拒绝，不等最终路径绕回。
function Assert-ProfileAncestors([string]$RelativePath, [string]$LogicalRoot, [string]$RepoPhysical) {
    $cursor = Resolve-PhysicalFile $LogicalRoot 0 $true $RepoPhysical
    $parts = @($RelativePath.Replace('/', '\').Split([char[]]'\', [StringSplitOptions]::None))
    for ($i = 0; $i -lt $parts.Count; $i++) {
        $part = $parts[$i]
        if ($part -eq '' -or $part -eq '.') { continue }
        if ($part -eq '..') {
            $cursor = [IO.Path]::GetDirectoryName((Remove-TrailingDirectorySeparator $cursor))
            if ([string]::IsNullOrEmpty($cursor)) { throw 'profile 祖先越出仓库根' }
        } else {
            $cursor = [IO.Path]::Combine($cursor, $part)
        }
        $entry = Get-Item -LiteralPath $cursor -Force -ErrorAction SilentlyContinue
        if ($entry -and $entry.PSIsContainer) {
            $cursor = Resolve-PhysicalFile $cursor 0 $true $RepoPhysical
        } elseif ($entry -and $i -lt ($parts.Count - 1)) {
            throw "profile 祖先不是目录：$cursor"
        }
        if (-not (Test-RepoPath $cursor $RepoPhysical $true)) {
            throw "profile 祖先目录位于仓库外：$cursor"
        }
    }
}

function Assert-DeploymentPathSafety([string]$DevRoot, [string]$Target) {
    # CODEX_HOME、GEMINI_CONFIG_DIR 与 DEV_ROOT 都必须由有效目录祖先展开，不能穿过普通文件。
    $extraDirs = New-Object 'System.Collections.Generic.List[string]'
    if ($env:DEPLOY_CODEX -ne '0') {
        $null = Resolve-PlannedPath $env:CODEX_HOME
        $extraDirs.Add($env:CODEX_HOME)
    }
    if ($env:DEPLOY_GEMINI -ne '0') {
        $null = Resolve-PlannedPath $env:GEMINI_CONFIG_DIR
        $extraDirs.Add($env:GEMINI_CONFIG_DIR)
    }
    $logicalDirectory = Remove-TrailingDirectorySeparator ([IO.Path]::GetFullPath($DevRoot))
    $logicalReserved = Remove-TrailingDirectorySeparator ([IO.Path]::GetFullPath($Target))
    # 先保留写入路径自身，再比较父目录物理化后的路径；不跟随 AGENTS.md 文件链接。
    $physicalDirectory = Remove-TrailingDirectorySeparator ((Resolve-PlannedPath $DevRoot))
    $physicalParent = Resolve-PlannedPath ([IO.Path]::GetDirectoryName($logicalReserved))
    $physicalReserved = Remove-TrailingDirectorySeparator ([IO.Path]::Combine($physicalParent, [IO.Path]::GetFileName($logicalReserved)))
    foreach ($pair in @(
        @{ Directory = $logicalDirectory; Reserved = $logicalReserved },
        @{ Directory = $physicalDirectory; Reserved = $physicalReserved }
    )) {
        if (Test-RepoPath $pair.Directory $pair.Reserved $true $true) {
            throw "DEV_ROOT 与 AGENTS.md 文件路径冲突：$DevRoot -> $Target"
        }
    }
    foreach ($dirPath in $extraDirs) {
        $dirLogical = Remove-TrailingDirectorySeparator ([IO.Path]::GetFullPath($dirPath))
        $dirPhysical = Remove-TrailingDirectorySeparator ((Resolve-PlannedPath $dirPath))
        foreach ($pair in @(
            @{ Directory = $dirLogical; Reserved = $logicalReserved },
            @{ Directory = $dirPhysical; Reserved = $physicalReserved }
        )) {
            if (Test-RepoPath $pair.Directory $pair.Reserved $true $true) {
                throw "配置目录与 AGENTS.md 文件路径冲突：$dirPath -> $Target"
            }
        }
    }
}

function Assert-AgentTargetSafety($Item, [string]$Target, [string]$Repo, [string]$ProfileWritePath) {
    $isLink = $item -and ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
    if ($isLink) {
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::Directory)) {
            throw "目标禁止目录符号链接或 Junction：$target -> $($item.Target)"
        }
        try { $resolved = Resolve-PhysicalFile $target }
        catch { throw "无法解析链接 $target -> $($item.Target)：$($_.Exception.Message)。请手动处理配置。" }
        if (-not (Test-RepoPath $resolved $repo)) {
            throw "外部链接禁止覆盖：$target -> $($item.Target)（$resolved）；请在源配置中手动加入 @$profileWritePath"
        }
    } elseif ($item -and $item.PSIsContainer) { throw "目标不能是目录：$target" }
    return [bool]$isLink
}

function Get-TargetFingerprint($Item, [bool]$IsLink, [byte[]]$Bytes) {
    if (-not $Item) { return 'missing' }
    if ($IsLink) {
        $links = [string]::Join([string][char]0, [string[]]$Item.Target)
        return 'link:' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($links))
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return 'file:' + $Bytes.Length + ':' + [int]$Item.Attributes + ':' + $Item.LastWriteTimeUtc.Ticks + ':' + [Convert]::ToBase64String($sha.ComputeHash($Bytes)) }
    finally { $sha.Dispose() }
}

# 哈希计算后再核验轻量元数据，避免摘要耗时窗口内的保存或属性修改。
function Get-TargetMetadata($Item) {
    if (-not $Item) { return 'missing' }
    $isReparse = [bool]($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)
    $linkMetadata = ''
    if ($isReparse) {
        $links = [string]::Join([string][char]0, [string[]]$Item.Target)
        $linkMetadata = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($links))
    }
    return ('{0}:{1}:{2}:{3}:{4}' -f $isReparse,
        $Item.Length, [int]$Item.Attributes, $Item.LastWriteTimeUtc.Ticks, $linkMetadata)
}
function Assert-TargetMetadata($ExpectedItem, [string]$Target, [string]$Repo, [string]$Profile) {
    $expectedMetadata = Get-TargetMetadata $ExpectedItem
    $freshItem = Get-Item -LiteralPath $Target -Force -ErrorAction SilentlyContinue
    $null = Assert-AgentTargetSafety $freshItem $Target $Repo $Profile
    if ((Get-TargetMetadata $freshItem) -cne $expectedMetadata) {
        throw "摘要计算后目标元数据已并发修改，未改动：$Target"
    }
}

try {
    if ($Mode -eq 'Environment') {
        $names = @('DEV_ROOT', 'AGENT_REPO_DIR', 'AGENTS_PROFILE')
        if ($env:DEPLOY_GEMINI -ne '0' -and -not [string]::IsNullOrEmpty($env:GEMINI_CONFIG_DIR)) {
            $names += 'GEMINI_CONFIG_DIR'
        }
        $previous = @{}
        $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
        try {
            $existingNames = @()
            if ($key) { $existingNames = @($key.GetValueNames()) }
            foreach ($name in $names) {
                $exists = $existingNames -contains $name
                $value = $null
                $kind = $null
                if ($exists) {
                    $value = $key.GetValue($name, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
                    $kind = $key.GetValueKind($name)
                }
                # 原不存在与原值为空串分别记录，且保留 REG_EXPAND_SZ 类型。
                $previous[$name] = @{ Exists = $exists; Value = $value; Kind = $kind }
            }
        } finally { if ($key) { $key.Dispose() } }
        $attempted = New-Object 'System.Collections.Generic.List[string]'
        try {
            foreach ($name in $names) {
                $value = [Environment]::GetEnvironmentVariable($name, 'Process')
                if ($name -eq 'AGENT_REPO_DIR') { $value = $env:REPO_PATH }
                $attempted.Add($name)
                [Environment]::SetEnvironmentVariable($name, $value, 'User')
            }
        } catch {
            $failure = $_
            $failedName = $name
            $rollbackErrors = @()
            # 注册表是 User 环境变量的持久化源；直接恢复才能保留已定义的空串。
            for ($i = $attempted.Count - 1; $i -ge 0; $i--) {
                $restoreName = $attempted[$i]
                $old = $previous[$restoreName]
                $restoreKey = $null
                try {
                    if ($old.Exists) {
                        $restoreKey = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
                        $restoreKey.SetValue($restoreName, $old.Value, $old.Kind)
                    } else {
                        $restoreKey = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
                        if ($restoreKey) { $restoreKey.DeleteValue($restoreName, $false) }
                    }
                } catch { $rollbackErrors += "${restoreName}：$($_.Exception.Message)" }
                finally { if ($restoreKey) { $restoreKey.Dispose() } }
            }
            if ($rollbackErrors.Count -gt 0) {
                throw "持久化变量 $failedName 失败：$($failure.Exception.Message)；部分回滚失败：$($rollbackErrors -join '; ')"
            }
            throw "持久化变量 $failedName 失败，已恢复原用户变量：$($failure.Exception.Message)"
        }
        Write-Output ('已写入用户环境变量：' + ($names -join '、'))
        exit 0
    }
    $deployCodex = $env:DEPLOY_CODEX -ne '0'
    $deployGemini = $env:DEPLOY_GEMINI -ne '0'
    if (-not $deployCodex -and -not $deployGemini) {
        throw '不能同时跳过 Codex 和 Gemini 部署'
    }
    $targets = New-Object 'System.Collections.Generic.List[string]'
    if ($deployCodex) {
        if ([string]::IsNullOrEmpty($env:AGENTS_TARGET)) { throw '缺少 AGENTS_TARGET 路径' }
        $targets.Add($env:AGENTS_TARGET)
    }
    if ($deployGemini) {
        if ([string]::IsNullOrEmpty($env:GEMINI_TARGET)) { throw '缺少 GEMINI_TARGET 路径' }
        if (-not $deployCodex -or -not $env:GEMINI_TARGET.Equals($env:AGENTS_TARGET, [StringComparison]::Ordinal)) {
            $targets.Add($env:GEMINI_TARGET)
        }
    }
    # Check / Validate 均在 bat 的 git pull、mkdir 之前执行本检查；Apply 也再次验证。
    foreach ($target in $targets) {
        Assert-DeploymentPathSafety $env:DEV_ROOT $target
    }
    $repo = Resolve-PhysicalFile $env:REPO_PATH 0 $true
    $profileName = $env:AGENTS_PROFILE
    if ($profileName.IndexOfAny([char[]]'*?') -ge 0) { throw 'profile 禁止使用通配符' }
    $profilePath = [IO.Path]::GetFullPath((Join-Path $env:REPO_PATH $profileName))
    if (-not (Test-RepoPath $profilePath $env:REPO_PATH)) {
        throw "profile 必须严格位于仓库内部：$profilePath"
    }
    Assert-ProfileAncestors $profileName $env:REPO_PATH $repo
    # Check 允许远端新增但本地尚不存在的 profile；Validate/Apply 强制存在。
    $profileWritePath = $profilePath
    $profileItem = Get-Item -LiteralPath $profilePath -Force -ErrorAction SilentlyContinue
    if ($profileItem -or $Mode -ne 'Check') {
        $profilePhysical = Resolve-PhysicalFile $profilePath 0 $false $repo
        if (-not (Test-RepoPath $profilePhysical $repo)) {
            throw "profile 真实路径位于仓库外：$profilePhysical"
        }
        # 校验物理目标，写入则保留选中的文件链接名。
        $profileParent = Resolve-PhysicalFile ([IO.Path]::GetDirectoryName($profilePath)) 0 $true $repo
        if (-not (Test-RepoPath $profileParent $repo $true)) {
            throw "profile 父目录位于仓库外：$profileParent"
        }
        $profileWritePath = [IO.Path]::Combine($profileParent, [IO.Path]::GetFileName($profilePath))
    } else {
        $plannedProfile = Resolve-PlannedPath $profilePath
        if (-not (Test-RepoPath $plannedProfile $repo)) {
            throw "profile 规划路径位于仓库外：$plannedProfile"
        }
    }
    # Get-Item -Force 同时识别隐藏链接与失效链接，禁止先 ReadAllLines。
    foreach ($target in $targets) {
        $item = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
        $null = Assert-AgentTargetSafety $item $target $repo $profileWritePath
    }
    if ($Mode -eq 'Check' -or $Mode -eq 'Validate') { exit 0 }
    foreach ($target in $targets) {
        $item = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
        $isLink = Assert-AgentTargetSafety $item $target $repo $profileWritePath
        $existing = [string[]]@()
        $actual = [byte[]]@()
        $renderedKind = if (-not $item) { 'missing' } elseif ($isLink) { 'link' } else { 'file' }
        if ($renderedKind -eq 'file') {
            $actual = [IO.File]::ReadAllBytes($target)
            $memory = [IO.MemoryStream]::new($actual, $false)
            $reader = [IO.StreamReader]::new($memory, [Text.Encoding]::UTF8, $true)
            try {
                $lines = New-Object 'System.Collections.Generic.List[string]'
                while (($line = $reader.ReadLine()) -ne $null) { $lines.Add($line) }
                $existing = $lines.ToArray()
            } finally { $reader.Dispose(); $memory.Dispose() }
        }
        $renderedFingerprint = Get-TargetFingerprint $item ([bool]$isLink) $actual
        $updated = [string[]](@('@' + $profileWritePath) + @($existing | Where-Object {
            -not (Test-RepoImport $_ $env:REPO_PATH) -and
            -not (Test-RepoImport $_ $repo)
        }))
        # 用预期字节比较，BOM、UTF-16 或 LF 旧文件也必须规范化。
        $utf8 = New-Object Text.UTF8Encoding($false)
        $expected = $utf8.GetBytes(($updated -join "`r`n") + "`r`n")
        $same = $false
        if ($item -and -not $isLink) {
            $same = [Convert]::ToBase64String($actual) -ceq [Convert]::ToBase64String($expected)
        }
        if ($same) {
            $item = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
            $isLink = Assert-AgentTargetSafety $item $target $repo $profileWritePath
            $sameKind = if (-not $item) { 'missing' } elseif ($isLink) { 'link' } else { 'file' }
            $sameBytes = [byte[]]@()
            if ($sameKind -eq 'file') { $sameBytes = [IO.File]::ReadAllBytes($target) }
            $sameFingerprint = Get-TargetFingerprint $item ([bool]$isLink) $sameBytes
            if ($sameKind -cne $renderedKind -or $sameFingerprint -cne $renderedFingerprint) {
                throw "幂等检查期间目标已并发修改，未改动：$target"
            }
            Assert-TargetMetadata $item $target $repo $profileWritePath
            Write-Output "AGENTS.md 无需变更：$target"
            Write-Output "已引入配置：@$profileWritePath"
            continue
        }
        $temp = Join-Path ([IO.Path]::GetDirectoryName($target)) ('.AGENTS.' + [Guid]::NewGuid().ToString('N') + '.tmp')
        $backup = $null
        $backupMoved = $false
        try {
            [IO.File]::WriteAllBytes($temp, $expected)
            $backupCandidate = $target + '.bak-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fffffff')
            $item = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
            $isLink = Assert-AgentTargetSafety $item $target $repo $profileWritePath
            $currentKind = if (-not $item) { 'missing' } elseif ($isLink) { 'link' } else { 'file' }
            $currentBytes = [byte[]]@()
            if ($currentKind -eq 'file') { $currentBytes = [IO.File]::ReadAllBytes($target) }
            $currentFingerprint = Get-TargetFingerprint $item ([bool]$isLink) $currentBytes
            if ($currentKind -cne $renderedKind -or $currentFingerprint -cne $renderedFingerprint) {
                throw "渲染后目标已并发修改，未改动：$target（$renderedKind -> $currentKind）"
            }
            Assert-TargetMetadata $item $target $repo $profileWritePath
            if ($isLink) {
                $backup = $backupCandidate
                [IO.File]::Move($target, $backup)
                $backupMoved = $true
                $item = $null
            }
            # Win32 ReplaceFileW/File.Move 不支持持目标句柄的条件替换；同进程终检后仍有最小平台调用间隙。
            if ($item -and -not $isLink) { [IO.File]::Replace($temp, $target, [System.Management.Automation.Language.NullString]::Value) }
            else { [IO.File]::Move($temp, $target) }
            if ($backupMoved) { Write-Output "旧链接已备份：$backup" }
            Write-Output "已更新：$target"
            Write-Output "已引入配置：@$profileWritePath"
        } catch {
            $failure = $_
            if ($backupMoved) {
                try { [IO.File]::Move($backup, $target) }
                catch { throw "写入失败且链接回滚失败，请恢复 $backup -> ${target}：$($_.Exception.Message)" }
            }
            throw $failure
        } finally {
            if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
        }
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
