# Switch, add or list committee bots on THIS machine (choices kept in bots.local.json: survive restarts and git pull).
#   powershell -ExecutionPolicy Bypass -File scripts\toggle_bot.ps1 -List
#   powershell -ExecutionPolicy Bypass -File scripts\toggle_bot.ps1 -Name GBPUSD -On     (or -Off)
#   powershell -ExecutionPolicy Bypass -File scripts\toggle_bot.ps1 -Add -Symbol EURJPY -SlAtr 1.5 -TpAtr 2.0
# The portal's Instruments panel calls this same script. Switching OFF stops the bot; a position it already opened
# stays open in MT5 with its stop and target.
param([string]$Name, [switch]$On, [switch]$Off, [switch]$List, [switch]$Json,
      [switch]$Add, [string]$Symbol, [double]$SlAtr = 1.5, [double]$TpAtr = 2.0, [double]$Lots = -1, [string]$Trail = $null)
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "svc_common.ps1")
$local = Read-Local

function Get-View {
    $cfg = Get-Bots $local
    foreach ($b in $cfg.bots) {
        $t = Get-ScheduledTask -TaskName "Svc-$($b.name)" -ErrorAction SilentlyContinue
        [pscustomobject]@{ name = $b.name; symbol = $b.symbol; on = [bool]$b.on; sl_atr = $b.sl_atr; tp_atr = $b.tp_atr; magic = $b.magic
                           trail = [string]$b.trail; logdir = $b.logdir; evidence = $b.evidence; added = [bool]($local.extra | Where-Object { $_.name -eq $b.name })
                           task = $(if ($t) { [string]$t.State } else { "not installed" }) }
    }
    foreach ($b in $cfg.paper) {
        $t = Get-ScheduledTask -TaskName "Svc-$($b.name)" -ErrorAction SilentlyContinue
        [pscustomobject]@{ name = $b.name; symbol = $b.symbol; on = [bool]$b.on; strategy = $(if ($b.strategy) { "setup $($b.strategy)" } else { "VWAP + 9 EMA" }); timeframe = $b.timeframe
                           lots = $(if ($b.lots) { [double]$b.lots } else { 0 }); risk = $b.risk; exit = $b.exit; magic = $b.magic; trail = [string]$b.trail
                           logdir = $b.logdir; evidence = $b.evidence; added = $false
                           task = $(if ($t) { [string]$t.State } else { "not installed" }) }
    }
}
function Show-View {
    $v = @(Get-View)
    if ($Json) { ConvertTo-Json @{ bots = $v; live = $local.live; installed = [bool]$local.python } -Depth 4 -Compress; return }
    $v | ForEach-Object { Write-Host ("{0,-8} {1,-4} task {2,-13} {3,-7} {4}" -f $_.name, $(if ($_.on) {"ON"} else {"off"}), $_.task, $_.symbol, $_.evidence) }
}
function Apply($bot, [switch]$Restart) {
    if (-not $local.python) { Write-Host "Saved. Not installed on this machine yet: run SETUP.bat or scripts\install_services.ps1."; return }
    $cfg = Get-Bots $local
    $p = $cfg.paper | Where-Object { $_.name -eq $bot }
    if ($p) { Update-PaperBot $p $local.python $local.live; return }        # rewrites the launcher with the current lots, restarts
    $b = $cfg.bots | Where-Object { $_.name -eq $bot }
    if ($Restart -and (Get-ScheduledTask -TaskName "Svc-$bot" -ErrorAction SilentlyContinue)) { Write-BotLauncher $b $cfg $local.python $local.live | Out-Null; Restart-BotPython $b; return }
    if (Get-ScheduledTask -TaskName "Svc-$bot" -ErrorAction SilentlyContinue) { Set-SvcState $bot $b.on }
    else { Install-Bot $b $cfg $local.python $local.live }
}

if ($Add) {
    $sym = $Symbol.Trim().ToUpper()
    if ($sym -notmatch '^[A-Z0-9._#]{2,20}$') { throw "invalid symbol '$Symbol'" }
    if ($SlAtr -le 0 -or $SlAtr -gt 10 -or $TpAtr -le 0 -or $TpAtr -gt 20) { throw "stop/target ATR out of range" }
    $cfg = Get-Bots $local
    if ($cfg.bots | Where-Object { $_.symbol -ieq $sym }) { throw "$sym is already in the list: switch it on instead" }
    $name = ($sym -replace '[^A-Z0-9]', '')
    $magic = 1 + ($cfg.bots | ForEach-Object { [int]$_.magic } | Measure-Object -Maximum).Maximum
    $local.extra = @($local.extra) + [pscustomobject]@{ name = $name; symbol = $sym; sl_atr = $SlAtr; tp_atr = $TpAtr; magic = $magic; logdir = "logs_$($name.ToLower())" }
    $local.enabled[$name] = $true
    Save-Local $local
    Apply $name
    if (-not $Json) { Write-Host "Added $sym (magic $magic) and switched it ON." }
    Show-View; return
}

if ($List -or -not $Name) { Show-View; return }
if ($Lots -ge 0) {
    $p = (Get-Bots $local).paper | Where-Object { $_.name -ieq $Name }
    if (-not $p) { throw "lot size can only be set for the VWAP bots, not '$Name'" }
    if ($Lots -gt 1) { throw "lot size must be 0 (risk sizing) to 1" }
    $local.lots[$p.name] = [math]::Round($Lots, 2)
    Save-Local $local
    Apply $p.name
    if (-not $Json) { Write-Host "$($p.name): $(if ($Lots) { "$Lots lots" } else { 'risk sizing' })." }
    Show-View; return
}
if ($PSBoundParameters.ContainsKey("Trail")) {
    $all = Get-Bots $local
    $bot = @($all.bots) + @($all.paper) | Where-Object { $_.name -ieq $Name }
    if (-not $bot) { throw "unknown bot '$Name'" }
    $t = ($Trail -replace '\s', '')
    if ($t -and $t -notmatch '^\d+(\.\d+)?(@\d+(\.\d+)?)?(,\d+(\.\d+)?(@\d+(\.\d+)?)?){0,4}$') { throw "trail: up to 5 dollar amounts like 100,50,20 or 20,50@200,100@400 (empty = off)" }
    if ($t) { $local.trail[$bot.name] = $t } else { $local.trail.Remove($bot.name) }
    Save-Local $local
    Apply $bot.name -Restart
    if (-not $Json) { Write-Host "$($bot.name): trailing stop $(if ($t) { $t } else { 'off' })." }
    Show-View; return
}
if ($On -eq $Off) { throw "say -On or -Off" }
$all = Get-Bots $local
$bot = @($all.bots) + @($all.paper) | Where-Object { $_.name -ieq $Name }
if (-not $bot) { throw "unknown bot '$Name'" }
$local.enabled[$bot.name] = [bool]$On
Save-Local $local
Apply $bot.name
if (-not $Json) { Write-Host "$($bot.name) $(if ($On) {'ON'} else {'off'})." }
Show-View
