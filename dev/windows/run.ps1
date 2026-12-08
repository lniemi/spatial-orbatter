# Runs inside the Windows machine (run.sh sends it): for each installed QGIS, the pytest
# suite and the editor's smoke run, against the copy of the repository in C:\so\repo.
param([string]$Only = '', [string]$Steps = 'tests smoke')
$ErrorActionPreference = 'Continue'
$repo = 'C:\so\repo'
$failed = 0
$results = @()

foreach ($qgis in Get-ChildItem 'C:\Program Files' -Directory -Filter 'QGIS *') {
    $release = $qgis.Name -replace '^QGIS ', ''
    if ($Only -and -not $release.StartsWith($Only)) { continue }
    $python = Get-ChildItem "$($qgis.FullName)\bin\python-qgis*.bat" | Select-Object -First 1
    $launcher = Get-ChildItem "$($qgis.FullName)\bin\qgis*.bat" |
        Where-Object { $_.Name -match '^qgis(-ltr)?\.bat$' } | Select-Object -First 1
    $row = [ordered]@{ QGIS = $release }

    if ($Steps -match 'tests') {
        Set-Location $repo
        $env:QGIS_PLUGIN_IN_CI = '1'
        & $python.FullName -m pip install -q --disable-pip-version-check pytest pytest-qt pytest-qgis 2>&1 | Out-Null
        & $python.FullName -m pytest -q -p no:cacheprovider 2>&1 | Select-Object -Last 15
        $row.tests = if ($LASTEXITCODE -eq 0) { 'pass' } else { $failed++; 'FAIL' }
    }

    if ($Steps -match 'smoke') {
        # A profile of its own with the plugin linked in, as dev/remote/run-local.sh makes.
        $home_ = "C:\so\home-$release"
        $profile_ = "$home_\profiles\default"
        Remove-Item $home_ -Recurse -Force -ErrorAction SilentlyContinue
        New-Item -ItemType Directory -Force "$profile_\python\plugins", "$profile_\QGIS" | Out-Null
        cmd /c mklink /J "$profile_\python\plugins\spatial_orbatter" "$repo\plugin" | Out-Null
        Copy-Item "$repo\dev\remote\QGIS3.ini" "$profile_\QGIS\QGIS3.ini"
        Copy-Item "$repo\dev\remote\QGIS3.ini" "$profile_\QGIS\QGIS4.ini"
        $env:RC_PORT = '8765'
        $env:RC_TOKEN = [guid]::NewGuid().ToString('N')
        $env:SPATIAL_ORBATTER_RC_PORT = $env:RC_PORT
        $env:SPATIAL_ORBATTER_RC_TOKEN = $env:RC_TOKEN
        $env:SPATIAL_ORBATTER_RC_DEV = '1'
        $env:SPATIAL_ORBATTER_FAULT_LOG = "$home_\fault.log"
        $env:PYTHONDONTWRITEBYTECODE = '1'
        # An SSH session has no desktop to show a window on. The screen description gives
        # the windowless display a size and a DPI (Qt 6; Qt 5 ignores it); its path is
        # relative because Qt splits the platform's parameters at colons.
        $env:QT_QPA_PLATFORM = 'offscreen:configfile=offscreen-screen.json'
        Start-Process $launcher.FullName -WindowStyle Hidden -WorkingDirectory "$repo\dev\remote" -ArgumentList `
            '--nologo', '--noversioncheck', '--profiles-path', $home_, '--code', "$repo\dev\remote\local_startup.py"
        Set-Location "$repo\dev\remote"
        $env:QT_QPA_PLATFORM = $null
        & $python.FullName rc.py wait 240 | Out-Null
        if ($LASTEXITCODE -eq 0) { & $python.FullName smoke.py 2>&1 | Where-Object { $_ -notmatch '^ok ' } }
        $row.smoke = if ($LASTEXITCODE -eq 0) { 'pass' } else { $failed++; 'FAIL' }
        Get-Process | Where-Object { $_.Name -match '^qgis.*-bin$' } | Stop-Process -Force
        if (Test-Path $env:SPATIAL_ORBATTER_FAULT_LOG) { Get-Content $env:SPATIAL_ORBATTER_FAULT_LOG | Select-Object -Last 40 }
    }
    $results += [pscustomobject]$row
}
$results | Format-Table -AutoSize
exit $failed
