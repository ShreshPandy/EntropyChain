<#
 run_docker_experiment.ps1 - ONE matched run on the DOCKER 7-validator testbed (Windows PowerShell 5.1+/7 with Docker Desktop).
 STATUS: written against the same contract as scripts/run_experiment.sh; NOT VERIFIED in the authoring environment (no Docker/PowerShell there).
 FRESH-EXPERIMENT semantics: creates a NEW testnet directory (testnets\<mode>_<runid>), never reuses databases, never overwrites results,
 refuses to start if containers named entropychain-validator-* already exist, and on exit stops ONLY this compose project.

 .\scripts\run_docker_experiment.ps1 -Mode adaptive_v3 -RunId pilot-01 [-Class pilot|smoke|research] [-Seed 1] [-MaxInFlight 200]
        [-Phases "0:100:100,100:150:500,150:220:100"] [-FaultStart 100] [-FaultEnd 150] [-NoFault] [-TxSize 250] [-ResultsRoot results]
#>
param(
  [Parameter(Mandatory)][ValidateSet('fixed','adaptive_v1','adaptive_v3')][string]$Mode,
  [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9._-]{1,64}$')][string]$RunId,
  [ValidateSet('pilot','smoke','research')][string]$Class = 'pilot',
  [int]$Seed = 1, [int]$MaxInFlight = 200, [int]$TxSize = 250,
  [string]$Phases = '0:100:100,100:150:500,150:220:100',
  [double]$FaultStart = 100, [double]$FaultEnd = 150, [switch]$NoFault,
  [string]$ResultsRoot = 'results'
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot; Set-Location $Root
$Py = (Get-Command python3 -ErrorAction SilentlyContinue); if (-not $Py) { $Py = Get-Command python }; $Py = $Py.Source
$canon = @{}; Get-Content 'experiments\canonical.env' | Where-Object { $_ -match '^[A-Z_]+=' } | ForEach-Object { $k,$v = $_ -split '=',2; $canon[$k] = $v.Trim('"') }
$N = [int]$canon['NUM_VALIDATORS']; $Out = Join-Path (Join-Path $ResultsRoot $Mode) $RunId
if (Test-Path $Out) { throw "REFUSING: $Out exists; results are never overwritten. Choose a new RunId." }
$TestnetDir = Join-Path $Root "testnets\${Mode}_${RunId}"; if (Test-Path $TestnetDir) { throw "REFUSING: $TestnetDir exists (stale state must not be inherited)." }
foreach ($d in 'raw','logs','analysis','verification') { New-Item -ItemType Directory -Force (Join-Path $Out $d) | Out-Null }
$Project = ("ec-" + ($RunId.ToLower() -replace '[^a-z0-9_-]','-')); $Fault = -not $NoFault
$Rpcs = (0..($N-1) | ForEach-Object { "http://127.0.0.1:$(26657+$_)" }) -join ','
$StatusPath = Join-Path $Out 'status.json'; $script:Status = @{ mode=$Mode; run_id=$RunId; run_class=$Class; seed=$Seed; fault_planned=$Fault; validators_ready=0 }
function Set-Status([string]$stage, [hashtable]$extra = @{}) {
  $script:Status.stage = $stage; $script:Status.updated_utc = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
  foreach ($k in $extra.Keys) { $script:Status[$k] = $extra[$k] }
  $tmp = "$StatusPath.tmp"; ($script:Status | ConvertTo-Json -Depth 5) | Set-Content -Encoding UTF8 $tmp; Move-Item -Force $tmp $StatusPath }
function Fail([string]$stage, [string]$msg) { Set-Status 'failed' @{ failed_stage=$stage; error=$msg }; throw "FAIL[$stage]: $msg" }
function Rpc($i,$path) { (Invoke-RestMethod -TimeoutSec 5 -Uri "http://127.0.0.1:$(26657+$i)$path").result }
$Done = $false; $ChaosJob = $null; $Compose = @('compose','-p',$Project)
try {
  Set-Status 'validating_config' @{ planned_duration_s = [int](($Phases -split ',' | ForEach-Object { [double](($_ -split ':')[1]) } | Measure-Object -Maximum).Maximum) }
  & docker version --format '{{.Server.Version}}' | Out-Null; if ($LASTEXITCODE) { Fail 'validating_config' 'Docker daemon not reachable' }
  $existing = & docker ps -a --format '{{.Names}}' | Where-Object { $_ -like 'entropychain-validator-*' }
  if ($existing) { Fail 'validating_config' "containers already exist ($($existing -join ', ')); stop/remove them yourself - this runner never touches pre-existing containers" }
  & docker compose config -q 2>&1 | Out-Null  # syntax check (TESTNET_DIR is injected below)
  Set-Status 'building_image'; & docker build -t entropychain-node:local --build-arg COMETBFT_VERSION=$($canon['COMETBFT_VERSION']) . ; if ($LASTEXITCODE) { Fail 'building_image' 'docker build failed (is go.sum committed? run scripts/finalize_deps.sh)' }
  Set-Status 'creating_fresh_testnet'
  foreach ($i in 0..($N-1)) { $h = Join-Path $TestnetDir "node$i"; New-Item -ItemType Directory -Force $h | Out-Null
    & docker run --rm --user root -v "${h}:/cometbft" entropychain-node:local -init-home /cometbft | Out-Null; if ($LASTEXITCODE) { Fail 'creating_fresh_testnet' "init-home failed for node$i" } }
  & $Py scripts\genesis_tool.py assemble --root $TestnetDir --style docker | Out-Null; if ($LASTEXITCODE) { Fail 'creating_fresh_testnet' 'genesis assembly failed' }
  & $Py scripts\genesis_tool.py validate --root $TestnetDir | Tee-Object (Join-Path $Out 'logs\genesis_validate.json') | Out-Null; if ($LASTEXITCODE) { Fail 'creating_fresh_testnet' 'genesis validation failed' }
  $GenesisHash = (Get-FileHash (Join-Path $TestnetDir 'node0\config\genesis.json') -Algorithm SHA256).Hash.ToLower()
  $env:TESTNET_DIR = $TestnetDir; $env:ENTROPYCHAIN_MODE = $Mode
  $cfgJson = & docker run --rm -e ENTROPYCHAIN_MODE=$Mode entropychain-node:local -print-config; if ($LASTEXITCODE) { Fail 'validating_config' 'controller config rejected' }
  $cfgJson | Set-Content -Encoding UTF8 (Join-Path $Out 'raw\controller_config.json'); $CfgHash = ($cfgJson | ConvertFrom-Json).config_hash
  Set-Status 'starting_validators'; & docker @Compose up -d; if ($LASTEXITCODE) { Fail 'starting_validators' 'docker compose up failed' }
  Set-Status 'waiting_readiness'; $ready = 0; $Ready = $null
  for ($t = 0; $t -lt 120; $t++) { $ready = 0
    foreach ($i in 0..($N-1)) { try { $s = Rpc $i '/status'; if ([int]$s.sync_info.latest_block_height -ge 3 -and -not $s.sync_info.catching_up) { $ready++ } } catch {} }
    Set-Status 'waiting_readiness' @{ validators_ready = $ready }
    if ($ready -eq $N) { $Ready = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'); break }; Start-Sleep 1 }
  if ($ready -ne $N) { Fail 'waiting_readiness' "only $ready/$N validators ready within 120 s" }
  foreach ($i in 0..($N-1)) { $q = Rpc $i '/abci_query?path="/entropy/state"'; $m = ([System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($q.response.value)) | ConvertFrom-Json).controller_mode
    if ($m -ne $Mode) { Fail 'mode_verification' "validator-$i runs mode '$m' instead of '$Mode'" } }
  if ((0..($N-1) | ForEach-Object { (Rpc $_ '/status').node_info.network } | Sort-Object -Unique).Count -ne 1) { Fail 'readiness' 'validators disagree on chain id' }
  $StartHeight = [int](Rpc 0 '/status').sync_info.latest_block_height
  if ($Fault) { # fault-injector preflight: rules must be installable BEFORE the clock starts
    foreach ($i in 5,6) { & docker exec "entropychain-validator-$i" iptables -L -n | Out-Null; if ($LASTEXITCODE) { Fail 'fault_preflight' "iptables unavailable in validator-$i (NET_ADMIN?)" } } }
  $T0 = [int][double]::Parse((Get-Date -UFormat %s)) + 8; $StartTs = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
  Set-Status 'running_workload' @{ t0_epoch=$T0; start_height=$StartHeight; ready_utc=$Ready; validators_ready=$N }
  # ONE experiment clock: the fault scheduler is started BEFORE traffic, as a tracked job, against the same T0.
  if ($Fault) {
    $ChaosLog = Join-Path $Out 'logs\chaos_events.log'
    $ChaosJob = Start-Job -ArgumentList $T0,$FaultStart,$FaultEnd,$ChaosLog -ScriptBlock {
      param($T0,$fs,$fe,$log)
      function Ep { [double]::Parse((Get-Date -UFormat %s)) }
      function Log($m) { "$((Get-Date).ToUniversalTime().ToString('o')) epoch=$(Ep) $m" | Add-Content $log }
      $rule = '-p','tcp','-m','multiport','--ports','26656','-m','statistic','--mode','random','--probability','0.2000','-m','comment','--comment','entropychain-chaos','-j','DROP'
      Start-Sleep -Seconds ([math]::Max(0, $T0 + $fs - (Ep)))
      foreach ($i in 5,6) { foreach ($c in 'INPUT','OUTPUT') { docker exec "entropychain-validator-$i" iptables -A $c @rule; if ($LASTEXITCODE) { Log "ERROR validator=$i could not install $c rule"; exit 2 } }; Log "FAULT_APPLIED packet_loss_pct=20 validator=$i tcp_port=26656 chains=INPUT,OUTPUT" }
      Start-Sleep -Seconds ([math]::Max(0, $T0 + $fe - (Ep)))
      foreach ($i in 5,6) { $dropped = (docker exec "entropychain-validator-$i" iptables -L -v -n -x | Select-String 'entropychain-chaos' | ForEach-Object { ($_ -split '\s+' | Where-Object { $_ })[0] -as [long] } | Measure-Object -Sum).Sum
        $n = 0; foreach ($c in 'INPUT','OUTPUT') { docker exec "entropychain-validator-$i" iptables -D $c @rule 2>$null; if ($LASTEXITCODE -eq 0) { $n++ } }
        Log "FAULT_REMOVED validator=$i tcp_port=26656 rules_removed=$n dropped_pkts_while_active=$dropped" }
    }
  }
  $Traffic = @('scripts\traffic_generator.py','--rpc-hosts',$Rpcs,'--start-epoch',$T0,'--phases',$Phases,'--seed',$Seed,'--max-in-flight',$MaxInFlight,'--tx-size-bytes',$TxSize,
               '--log-csv',(Join-Path $Out 'raw\traffic_send_log.csv'),'--manifest-out',(Join-Path $Out 'raw\traffic_manifest.json'))
  & $Py @Traffic *> (Join-Path $Out 'logs\traffic.out'); if ($LASTEXITCODE) { Fail 'running_workload' "traffic generator exited $LASTEXITCODE" }
  Set-Status 'draining'; Start-Sleep 15
  if ($ChaosJob) { Wait-Job $ChaosJob -Timeout 60 | Out-Null; if ($ChaosJob.State -ne 'Completed') { Fail 'fault_injection' "fault scheduler state=$($ChaosJob.State); fault window INVALID" }; Receive-Job $ChaosJob | Out-Null }
  $EndTs = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'); $EndHeight = [int](Rpc 0 '/status').sync_info.latest_block_height
  Set-Status 'verifying' @{ end_height = $EndHeight }
  $va = @('scripts\verify_tier1.py','--hosts',$Rpcs,'--from-height',1,'--min-decisions',0,'--report',(Join-Path $Out 'verification\verify_tier1.json'),'--csv-out',(Join-Path $Out 'verification\rpc_effective_synchrony.csv')); if ($Mode -eq 'fixed') { $va += '--expect-none' }
  & $Py @va | Set-Content (Join-Path $Out 'verification\verify_summary.json'); $Vrc = $LASTEXITCODE
  Set-Status 'collecting'
  & $Py scripts\analyze_and_plot.py collect --rpc http://127.0.0.1:26657 --label $Mode --t0-epoch $T0 --start-height $StartHeight --verification-csv (Join-Path $Out 'verification\rpc_effective_synchrony.csv') --out (Join-Path $Out 'analysis\per_height.csv') | Set-Content (Join-Path $Out 'analysis\collect_summary.json'); if ($LASTEXITCODE) { Fail 'collecting' 'collector failed' }
  foreach ($i in 0..($N-1)) { & docker logs "entropychain-validator-$i" *> (Join-Path $Out "logs\node$i.log") }
  if ($Fault) { foreach ($i in 5,6) { & docker exec "entropychain-validator-$i" iptables -L -n | Select-String 'entropychain-chaos' } | Out-Null
    $fin = foreach ($i in 5,6) { $r = & docker exec "entropychain-validator-$i" iptables -L -n | Select-String 'entropychain-chaos'; if ($r) { "validator-${i}: ACTIVE chaos rules" } else { "validator-${i}: NO chaos rules active (clean)" } }; $fin | Set-Content (Join-Path $Out 'logs\chaos_final_status.txt') }
  & $Py scripts\write_manifest.py --out $Out --mode $Mode --run-id $RunId --seed $Seed --max-in-flight $MaxInFlight --phases $Phases --fault ([int]$Fault) --fault-start $FaultStart --fault-end $FaultEnd `
     --t0 $T0 --start-ts $StartTs --end-ts $EndTs --genesis-hash $GenesisHash --verifier-rc $Vrc --start-height $StartHeight --end-height $EndHeight --tx-size $TxSize --run-class $Class `
     --config-hash $CfgHash --ready-utc $Ready --go-version "$((& docker run --rm --entrypoint sh golang:1.24.13-bookworm -c 'go version') 2>&1)" --testbed "docker compose, 7 containers (512MB/1CPU each)"
  if ($LASTEXITCODE) { Fail 'manifest' 'manifest writer failed' }
  Set-Status 'classifying'; & $Py scripts\classify_run.py $Out | Set-Content (Join-Path $Out 'validity.json'); $valid = ($LASTEXITCODE -eq 0)
  $Done = $true; Set-Status 'complete' @{ valid = $valid; end_height = $EndHeight }
  Write-Host "run complete: $Mode/$RunId valid=$valid"
} finally {
  if ($ChaosJob) { Stop-Job $ChaosJob -ErrorAction SilentlyContinue; Remove-Job $ChaosJob -Force -ErrorAction SilentlyContinue }
  # faults live inside the containers' network namespaces and disappear with them; remove explicitly first if still up
  foreach ($i in 5,6) { foreach ($c in 'INPUT','OUTPUT') { & docker exec "entropychain-validator-$i" iptables -D $c -p tcp -m multiport --ports 26656 -m statistic --mode random --probability 0.2000 -m comment --comment entropychain-chaos -j DROP 2>$null | Out-Null } }
  & docker @Compose down --remove-orphans 2>$null | Out-Null   # ONLY this compose project
  if (-not $Done -and (Test-Path $StatusPath) -and ((Get-Content $StatusPath -Raw | ConvertFrom-Json).stage -ne 'failed')) { Set-Status 'failed' @{ failed_stage = $script:Status.stage; error = 'run aborted before completion' } }
}
