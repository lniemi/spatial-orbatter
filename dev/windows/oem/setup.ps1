# What the test machine needs beyond Windows: an SSH server that takes the key from
# setup.sh, and the QGIS releases to test against, side by side under C:\Program Files.
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

$qgis = @(
    'QGIS-OSGeo4W-3.44.16-1.msi',   # long-term release
    'QGIS-OSGeo4W-4.4.0-1.msi'      # latest release
)

Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
Set-Service -Name sshd -StartupType Automatic
Start-Service sshd
# The first user is an administrator, and for those sshd reads this file, not ~\.ssh.
$keys = 'C:\ProgramData\ssh\administrators_authorized_keys'
Copy-Item C:\OEM\authorized_keys $keys -Force
icacls $keys /inheritance:r /grant 'Administrators:F' /grant 'SYSTEM:F'
New-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShell -PropertyType String -Force `
    -Value 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
if (-not (Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server' -Enabled True `
        -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22
}

foreach ($msi in $qgis) {
    $file = "C:\OEM\$msi"
    curl.exe --location --retry 10 --retry-all-errors --continue-at - --silent --show-error `
        --output $file "https://qgis.org/downloads/$msi"
    Start-Process msiexec.exe -ArgumentList '/i', "`"$file`"", '/qn', '/norestart' -Wait
    Remove-Item $file
}
Get-ChildItem 'C:\Program Files' -Filter 'QGIS*' | Select-Object -ExpandProperty Name
'setup finished'
