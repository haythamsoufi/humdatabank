# Deploy IFRC Databank Backoffice container to Azure App Service from a workstation.
#
# BREAK-GLASS TOOL. The normal path is the GitHub workflow "Deploy to Webapp"
# (.github/workflows/deploy-to-webapp.yml): it verifies CI, deploys by immutable SHA and smoke-tests.
# This script follows the same rules unless you pass -BreakGlass:
#   * deploys the immutable :<git sha> image (never the mutable staging|production tag), after
#     recording the previous image so you can roll back;
#   * refuses unless the working tree is clean and HEAD is pushed; PROD additionally needs the
#     `main` branch, HEAD == origin/main, and a green "Backoffice CI gate" for HEAD (checked with gh);
#   * STAGING may skip only the CI-gate check with -SkipCiCheck (the workflow's skip_ci_check
#     input is hidden; see .github/workflows/SETUP.md "Hidden deploy inputs").
# -BreakGlass overrides every refusal above. It requires -Reason, an extra typed confirmation, prints a
# warning and writes an AUDIT line (console + %TEMP%\azure_webapp_deploy_audit.log). Paste that line into the
# incident ticket. It does NOT run the workflow's /health/ready smoke check: verify the deploy yourself.
#
# Usage (from repo root via azure_webapp_tools.bat or directly):
#   .\azure-webapp\azure_webapp_deploy.ps1 -EnvironmentLabel STAGING -WebApp ifrc-databank-staging-2 `
#       -ResourceGroup ifrctgo001rg -Subscription f585c1c3-801b-4641-8d7f-145aa50ffb04
#   Exception path:  ... -BreakGlass -Reason "INC-1234: CI runners down, hotfix for login loop"
#
# Advanced: -ForceStaticUpload  -SkipBuild (image :<sha> must already exist in ACR)  -SkipStaticUpload
#           -ReleaseLabel v1.8  -EnableSshServer (SSH image variant :<sha>-ssh, staging troubleshooting only)
#
# Image build uses env var QUARTO_SHA256 (sha256 of the Quarto .deb, see Backoffice/Dockerfile); a warning is
# printed when it is unset. Same value as the repository variable QUARTO_SHA256 used by the workflow.
#
# Optional: azure_webapp.local.env with AZURE_STORAGE_CONNECTION_STRING for static asset upload only.
# Keep this file PowerShell 5.1 compatible and ASCII only (no ternary, ??, && or non-ASCII characters).

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('PROD', 'STAGING')]
    [string]$EnvironmentLabel,

    [Parameter(Mandatory = $true)]
    [string]$WebApp,

    [Parameter(Mandatory = $true)]
    [string]$ResourceGroup,

    [Parameter(Mandatory = $true)]
    [string]$Subscription,

    # Subscription that hosts ACR ifrcimage (used briefly to obtain a push token).
    [string]$AcrSubscription = '3e33b4c1-ada7-4922-9113-b9e41eaf1797',

    [string]$ReleaseLabel = '',
    [switch]$ForceStaticUpload,
    [switch]$SkipBuild,
    [switch]$SkipStaticUpload,

    # Override the clean-tree / main / CI-gate refusals. Needs -Reason. Audited.
    [switch]$BreakGlass,
    [string]$Reason = '',
    # STAGING only: skip just the "Backoffice CI gate" check (everything else still applies).
    [switch]$SkipCiCheck,
    # Build the image variant that includes sshd (tag :<sha>-ssh; the mutable tag is not moved).
    [switch]$EnableSshServer
)

$ErrorActionPreference = 'Stop'

# Docker/az write warnings to stderr; don't treat those as terminating errors (PowerShell 7+).
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

function Invoke-External {
    param(
        [Parameter(Mandatory = $true)]
        [scriptblock]$Command,
        [switch]$ShowOutput
    )
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $exitCode = 1
    try {
        if ($ShowOutput) {
            & $Command 2>&1 | ForEach-Object { Write-Host $_ }
        } else {
            & $Command *> $null
        }
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $oldEap
    }
    # Unary comma: return exit code only, not mixed with command stdout on the pipeline.
    return ,$exitCode
}

function Test-DockerDaemon {
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & docker ps -q *> $null
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $oldEap
    }
}

$AcrRegistry = 'ifrcimage.azurecr.io'
$AcrName = 'ifrcimage'
$ImageRepo = 'databank_backend'
$BuildCacheRef = "${AcrRegistry}/${ImageRepo}:buildcache"
$DefaultReleaseLabel = 'v1.7'
. (Join-Path $PSScriptRoot 'azure_webapp_config.ps1')
$RepoRoot = Get-AzureWebAppRepoRoot
$Dockerfile = Join-Path $RepoRoot 'Backoffice\Dockerfile'
$DockerContext = Join-Path $RepoRoot 'Backoffice'
$StaticUploadScript = Join-Path $RepoRoot 'Backoffice\azure\upload-static-assets.sh'
$LocalEnvFile = Join-Path $RepoRoot 'azure_webapp.local.env'

function Write-Step { param([string]$Message) Write-Host "`n=== $Message ===" -ForegroundColor Cyan }
function Write-Ok { param([string]$Message) Write-Host "OK: $Message" -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host "WARN: $Message" -ForegroundColor Yellow }
function Write-Err { param([string]$Message) Write-Host "ERROR: $Message" -ForegroundColor Red }

function Import-LocalEnvFile {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $false
    }
    Write-Ok "Loaded secrets from $(Split-Path -Leaf $Path)"
    Get-Content -LiteralPath $Path | ForEach-Object {
        $line = $_.Trim()
        if ($line -match '^\s*#' -or $line -eq '') { return }
        if ($line -match '^([^=]+)=(.*)$') {
            $name = $matches[1].Trim()
            $value = $matches[2].Trim().Trim('"').Trim("'")
            Set-Item -Path "Env:$name" -Value $value
        }
    }
    return $true
}

function Get-AzCommandOutput {
    param([Parameter(Mandatory = $true)][string[]]$AzArgs)
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = az @AzArgs 2>&1
        if ($LASTEXITCODE -ne 0) { return $null }
        $text = ($out | Out-String).Trim()
        if ([string]::IsNullOrWhiteSpace($text)) { return $null }
        return $text
    } finally {
        $ErrorActionPreference = $oldEap
    }
}

function Assert-Command {
    param([string]$Name, [string]$InstallHint)
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        Write-Err "$Name not found in PATH. $InstallHint"
        exit 1
    }
}

function Get-EnvironmentImageTag {
    param([Parameter(Mandatory = $true)][string]$EnvironmentLabel)
    if ($EnvironmentLabel -eq 'PROD') { return 'production' }
    return 'staging'
}

function Get-GitOutput {
    param([string[]]$GitArgs)
    Push-Location $RepoRoot
    try {
        $out = & git @GitArgs 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        return ($out | Out-String).Trim()
    } finally {
        Pop-Location
    }
}

function Test-FilesChangedSincePreviousCommit {
    param([string[]]$Paths)
    $gitArgs = @('diff', '--name-only', 'HEAD^..HEAD', '--') + @($Paths)
    $changed = Get-GitOutput -GitArgs $gitArgs
    if ($null -eq $changed) {
        # No parent commit - treat as changed (first deploy / shallow clone).
        return $true
    }
    return [bool]$changed
}

function Get-LatestReleaseTag {
    param([string]$FallbackTag)
    $remote = Get-GitOutput -GitArgs @('remote', 'get-url', 'origin')
    if ($remote -match 'github\.com[:/](?<owner>[^/]+)/(?<repo>[^/.]+)') {
        $owner = $Matches['owner']
        $repo = $Matches['repo'] -replace '\.git$', ''
        $apiUrl = "https://api.github.com/repos/$owner/$repo/releases/latest"
        try {
            if (Get-Command gh -ErrorAction SilentlyContinue) {
                $tag = gh release view --repo "$owner/$repo" --json tagName -q '.tagName' 2>$null
                if ($tag) {
                    Write-Ok "Latest GitHub release tag: $tag"
                    return $tag
                }
            }
            $response = Invoke-RestMethod -Uri $apiUrl -Headers @{ 'User-Agent' = 'ifrc-databank-deploy' } -ErrorAction Stop
            if ($response.tag_name) {
                Write-Ok "Latest GitHub release tag: $($response.tag_name)"
                return $response.tag_name
            }
        } catch {
            Write-Warn "Could not resolve latest GitHub release; using deploy tag $FallbackTag for APP_VERSION."
        }
    }
    return $FallbackTag
}

function Assert-DockerRunning {
    Write-Ok 'Checking Docker daemon...'
    if (-not (Test-DockerDaemon)) {
        Write-Err 'Docker is not running. Start Docker Desktop and try again.'
        exit 1
    }
    Write-Ok 'Docker daemon is running.'
}

function Invoke-AcrLogin {
    param(
        [Parameter(Mandatory = $true)]
        [string]$WebAppSubscription
    )

    Assert-DockerRunning

    $azShowExit = Invoke-External { az account show --output none }
    if ($azShowExit -ne 0) {
        Write-Err 'Not signed in to Azure CLI. Run: az login'
        exit 1
    }

    Write-Ok "Logging in to $AcrRegistry via az login (AcrPush required) ..."

    $acrLoginExit = 1
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($AcrSubscription -and $AcrSubscription -ne $WebAppSubscription) {
            Write-Ok "Using ACR subscription $AcrSubscription ..."
            az account set --subscription $AcrSubscription | Out-Null
        }

        # Prefer az acr login: configures Docker's ACR credential helper (avoids oversized Authorization headers).
        Write-Host '  az acr login (Docker credential helper) ...' -ForegroundColor DarkGray
        $acrLoginExit = Invoke-External -ShowOutput { az acr login --name $AcrName --subscription $AcrSubscription }

        if ($acrLoginExit -ne 0) {
            Write-Warn '  az acr login failed; trying registry-scoped --expose-token ...'
            $jsonText = Get-AzCommandOutput -AzArgs @(
                'acr', 'login',
                '--name', $AcrName,
                '--subscription', $AcrSubscription,
                '--expose-token',
                '-o', 'json'
            )
            if ($jsonText) {
                $acrInfo = $jsonText | ConvertFrom-Json
                $loginServer = if ($acrInfo.loginServer) { $acrInfo.loginServer } else { $AcrRegistry }
                $accessToken = $acrInfo.accessToken
                $acrLoginExit = Invoke-External -ShowOutput {
                    $accessToken | docker login $loginServer -u 00000000-0000-0000-0000-000000000000 --password-stdin
                }
            }
        }
    } finally {
        az account set --subscription $WebAppSubscription | Out-Null
        $ErrorActionPreference = $oldEap
    }

    if ($acrLoginExit -ne 0) {
        Write-Err @"
ACR login failed.

If you saw '400 Request Header Or Cookie Too Large', avoid piping a large AAD token into docker login.
Use the credential helper instead:

  az account set --subscription $AcrSubscription
  az acr login --name $AcrName

Requires AcrPush on '$AcrName'. Run: az login
"@
        exit 1
    }

    Write-Ok 'ACR login succeeded via az login.'
}

function Invoke-BashScript {
    param(
        [string]$ScriptPath,
        [hashtable]$EnvVars = @{}
    )
    $bash = $null
    foreach ($candidate in @(
        (Get-Command bash -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        "${env:ProgramFiles}\Git\bin\bash.exe",
        "${env:ProgramFiles(x86)}\Git\bin\bash.exe"
    )) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            $bash = $candidate
            break
        }
    }
    if (-not $bash) {
        Write-Err "bash not found (install Git for Windows). Required for upload-static-assets.sh"
        exit 1
    }

    foreach ($key in $EnvVars.Keys) {
        Set-Item -Path "Env:$key" -Value $EnvVars[$key]
    }

    $posixScript = $ScriptPath -replace '\\', '/'
    & $bash -lc "chmod +x '$posixScript'; '$posixScript'"
    if ($LASTEXITCODE -ne 0) {
        Write-Err "Static upload script failed (exit $LASTEXITCODE)."
        exit 1
    }
}

function Write-AuditLine {
    param([string]$Mode, [string]$Detail)
    $stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    $who = "$env:USERNAME@$([Environment]::MachineName)"
    $line = "AUDIT azure_webapp_deploy mode=$Mode utc=$stamp user=$who env=$EnvironmentLabel webapp=$WebApp sha=$gitSha image=$imageDeploy $Detail"
    Write-Host $line -ForegroundColor Magenta
    try {
        Add-Content -LiteralPath (Join-Path $env:TEMP 'azure_webapp_deploy_audit.log') -Value $line
    } catch {
        Write-Warn "Could not append to the local audit log: $($_.Exception.Message)"
    }
}

function Get-CiGateConclusion {
    # Returns 'success', another conclusion, 'none' (no such check run) or $null (could not query).
    param([string]$Sha)
    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { return $null }
    $remote = Get-GitOutput -GitArgs @('remote', 'get-url', 'origin')
    if ($remote -notmatch 'github\.com[:/](?<owner>[^/]+)/(?<repo>[^/.]+)') { return $null }
    $slug = "$($Matches['owner'])/$($Matches['repo'])"
    $oldEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $json = gh api "repos/$slug/commits/$Sha/check-runs?per_page=100" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $parsed = ($json | Out-String) | ConvertFrom-Json
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $oldEap
    }
    $runs = @($parsed.check_runs | Where-Object { $_.name -eq 'Backoffice CI gate' } | Sort-Object -Property started_at -Descending)
    if ($runs.Count -eq 0) { return 'none' }
    if ($runs[0].status -ne 'completed') { return 'in_progress' }
    return [string]$runs[0].conclusion
}

function Get-DeployGateViolations {
    $violations = New-Object System.Collections.ArrayList
    $branch = Get-GitOutput -GitArgs @('rev-parse', '--abbrev-ref', 'HEAD')
    $dirty = Get-GitOutput -GitArgs @('status', '--porcelain')
    if ($dirty) { [void]$violations.Add('working tree has uncommitted changes (the image would not match the SHA tag)') }

    $fetchExit = Invoke-External { git -C $RepoRoot fetch --quiet origin }
    if ($fetchExit -ne 0) { Write-Warn 'git fetch origin failed; remote comparisons below may be stale.' }

    if ($EnvironmentLabel -eq 'PROD') {
        if ($branch -ne 'main') { [void]$violations.Add("PROD deploys only from 'main' (current branch: $branch)") }
        $originMain = Get-GitOutput -GitArgs @('rev-parse', 'origin/main')
        if ($originMain -ne $gitSha) { [void]$violations.Add('HEAD is not origin/main (push/merge first, or pull)') }
    } else {
        $remoteBranches = Get-GitOutput -GitArgs @('branch', '-r', '--contains', $gitSha)
        if (-not $remoteBranches) { [void]$violations.Add('HEAD is not on any remote branch (push it so CI can run)') }
    }

    $skipGate = ($SkipCiCheck.IsPresent -and $EnvironmentLabel -eq 'STAGING')
    if ($SkipCiCheck.IsPresent -and $EnvironmentLabel -eq 'PROD') {
        [void]$violations.Add('-SkipCiCheck is not allowed for PROD (use -BreakGlass with a -Reason)')
    }
    if ($skipGate) {
        Write-Warn 'STAGING: skipping the "Backoffice CI gate" check (-SkipCiCheck).'
    } else {
        $gate = Get-CiGateConclusion -Sha $gitSha
        if ($null -eq $gate) {
            [void]$violations.Add('could not verify the "Backoffice CI gate" check (needs the gh CLI, signed in, and a GitHub origin)')
        } elseif ($gate -ne 'success') {
            [void]$violations.Add("the 'Backoffice CI gate' check for this commit is '$gate', not 'success'")
        }
    }
    return $violations.ToArray()
}

Import-LocalEnvFile -Path $LocalEnvFile | Out-Null

Write-Step 'Preflight'
Assert-Command -Name 'az' -InstallHint 'Install: https://aka.ms/installazurecliwindows'
if (-not $SkipBuild) {
    Assert-Command -Name 'docker' -InstallHint 'Install Docker Desktop.'
}
Assert-Command -Name 'git' -InstallHint 'Install Git.'

Write-Ok "Setting subscription $Subscription"
az account set --subscription $Subscription
if ($LASTEXITCODE -ne 0) {
    Write-Err "Failed to set subscription $Subscription. Run 'az login' and verify access."
    exit 1
}

if (-not (Test-Path -LiteralPath $Dockerfile)) {
    Write-Err "Dockerfile not found: $Dockerfile"
    exit 1
}

$gitSha = Get-GitOutput -GitArgs @('rev-parse', 'HEAD')
if (-not $gitSha) {
    Write-Err 'Could not resolve git HEAD. Run from a git checkout.'
    exit 1
}
Write-Ok "Git SHA: $gitSha"

$imageTag = Get-EnvironmentImageTag -EnvironmentLabel $EnvironmentLabel

# Immutable tag deployed to the Web App. The SSH variant has its own tag and never moves the mutable one.
$shaTag = $gitSha
if ($EnableSshServer) { $shaTag = "$gitSha-ssh" }
$imageDeploy = "${AcrRegistry}/${ImageRepo}:$shaTag"

Write-Step 'Deploy gates (same rules as the GitHub workflow)'
$gateViolations = @(Get-DeployGateViolations)
if ($gateViolations.Count -gt 0) {
    foreach ($v in $gateViolations) { Write-Warn "gate: $v" }
    if (-not $BreakGlass) {
        Write-Err 'Refusing to deploy. Fix the points above, use the GitHub workflow "Deploy to Webapp", or - for a real emergency only - re-run with -BreakGlass -Reason "<ticket + why>".'
        exit 1
    }
    if ([string]::IsNullOrWhiteSpace($Reason)) {
        Write-Err '-BreakGlass requires -Reason "<ticket + why>".'
        exit 1
    }
    Write-Host ''
    Write-Warn '*** BREAK-GLASS DEPLOY: CI/main/clean-tree gates are being BYPASSED ***'
    Write-Warn "Reason: $Reason"
    $bg = Read-Host "Type 'BREAK-GLASS' to continue"
    if ($bg -ne 'BREAK-GLASS') {
        Write-Warn 'Break-glass deploy cancelled.'
        exit 0
    }
    Write-AuditLine -Mode 'break-glass' -Detail ("bypassed=[" + ($gateViolations -join '; ') + "] reason=[" + $Reason + "]")
} else {
    if ($BreakGlass) { Write-Warn '-BreakGlass was set but no gate failed; deploying through the standard path.' }
    Write-Ok 'All gates passed.'
    Write-AuditLine -Mode 'standard' -Detail ''
}

if (-not $ReleaseLabel) {
    $ReleaseLabel = Read-Host "Release label for APP_VERSION [$DefaultReleaseLabel]"
    if ([string]::IsNullOrWhiteSpace($ReleaseLabel)) { $ReleaseLabel = $DefaultReleaseLabel }
}
$ReleaseLabel = $ReleaseLabel.Trim()
Write-Ok "ACR image tag: $imageTag (environment-scoped)"
Write-Ok "Release label: $ReleaseLabel"

if ($EnvironmentLabel -eq 'PROD') {
    Write-Host ''
    Write-Warn "You selected PRODUCTION ($WebApp)."
    $confirm = Read-Host "Type 'yes' to deploy to PRODUCTION"
    if ($confirm -ne 'yes') {
        Write-Warn 'Production deploy cancelled.'
        exit 0
    }
}

$staticContainer = if ($EnvironmentLabel -eq 'PROD') { 'static' } else { 'static-staging' }
$imageTagVersion = "${AcrRegistry}/${ImageRepo}:$imageTag"
$imageTagSha = $imageDeploy
$latestReleaseTag = Get-LatestReleaseTag -FallbackTag $ReleaseLabel

$depsChanged = Test-FilesChangedSincePreviousCommit -Paths @(
    'Backoffice/requirements.txt',
    'Backoffice/Dockerfile',
    'Backoffice/.dockerignore'
)
if ($depsChanged) {
    Write-Ok 'Dependency-related files changed - will refresh registry build cache.'
} else {
    Write-Ok 'No dependency file changes - fast build path (cache-from only).'
}

if (-not $SkipBuild) {
    Write-Step 'ACR login'
    Invoke-AcrLogin -WebAppSubscription $Subscription

    Write-Step 'Build and push container image'
    $quartoSha = [Environment]::GetEnvironmentVariable('QUARTO_SHA256')
    if ([string]::IsNullOrWhiteSpace($quartoSha)) {
        Write-Warn 'QUARTO_SHA256 is not set - the Quarto download in the image build is NOT checksum-verified (see Backoffice/Dockerfile).'
        $quartoSha = ''
    }
    $sshFlag = 'false'
    if ($EnableSshServer) {
        $sshFlag = 'true'
        Write-Warn "Building the SSH-enabled image variant ($shaTag); the mutable $imageTag tag is NOT updated."
    }
    $buildArgs = @(
        'buildx', 'build',
        '--platform', 'linux/amd64',
        '--file', $Dockerfile,
        '--tag', $imageTagSha
    )
    if (-not $EnableSshServer) {
        # Mutable convenience tag only; the Web App is pointed at the immutable SHA tag below.
        $buildArgs += @('--tag', $imageTagVersion)
    }
    $buildArgs += @(
        '--build-arg', "ASSET_VERSION=$gitSha",
        '--build-arg', "GIT_SHA=$gitSha",
        '--build-arg', "RELEASE_VERSION=$ReleaseLabel",
        '--build-arg', "LATEST_RELEASE_TAG=$latestReleaseTag",
        '--build-arg', "ENABLE_SSH_SERVER=$sshFlag",
        '--build-arg', "QUARTO_SHA256=$quartoSha",
        '--build-arg', 'BUILDKIT_INLINE_CACHE=1',
        '--cache-from', "type=registry,ref=$BuildCacheRef",
        '--provenance=false',
        '--push'
    )
    if ($depsChanged) {
        $buildArgs += @('--cache-to', "type=registry,ref=$BuildCacheRef,mode=max")
    }
    $buildArgs += $DockerContext

    Write-Host ("docker " + ($buildArgs -join ' '))
    Write-Host 'Build/push can take 10-20 minutes on first run - progress lines appear below.' -ForegroundColor DarkGray
    $buildExit = Invoke-External -ShowOutput { docker @buildArgs }
    if ($buildExit -ne 0) {
        Write-Err 'Docker build/push failed.'
        exit 1
    }
    if ($EnableSshServer) {
        Write-Ok "Pushed $imageTagSha"
    } else {
        Write-Ok "Pushed $imageTagSha and $imageTagVersion"
    }
} else {
    Write-Warn 'SkipBuild set - checking that the SHA image already exists in ACR.'
    $existsExit = Invoke-External { az acr repository show --name $AcrName --subscription $AcrSubscription --image "${ImageRepo}:$shaTag" --output none }
    if ($existsExit -ne 0) {
        Write-Err "Image ${ImageRepo}:$shaTag was not found in $AcrRegistry (or az is not signed in / lacks access). Build it first (omit -SkipBuild)."
        exit 1
    }
    Write-Ok "Found ${ImageRepo}:$shaTag in ACR."
}

Write-Step 'Deploy container to Azure Web App'
$previousImage = Get-AzCommandOutput -AzArgs @('webapp', 'config', 'show', '--name', $WebApp, '--resource-group', $ResourceGroup, '--query', 'linuxFxVersion', '--output', 'tsv')
if ($previousImage) {
    $previousImageName = $previousImage -replace '^DOCKER\|', ''
    Write-Ok "Previous image (roll back to this if needed): $previousImageName"
    Write-Host "  az webapp config container set --name $WebApp --resource-group $ResourceGroup --container-image-name $previousImageName" -ForegroundColor DarkGray
} else {
    Write-Warn 'Could not read the current image; note it from the portal before relying on rollback.'
}
az webapp config container set `
    --name $WebApp `
    --resource-group $ResourceGroup `
    --container-image-name $imageTagSha `
    --output none
if ($LASTEXITCODE -ne 0) {
    Write-Err 'Failed to set container image on Web App.'
    exit 1
}

az webapp restart --name $WebApp --resource-group $ResourceGroup --output none
if ($LASTEXITCODE -ne 0) {
    Write-Err 'Web App restart failed.'
    exit 1
}
Write-Ok "Web App '$WebApp' is pulling $imageTagSha"

$shouldUploadStatic = $ForceStaticUpload.IsPresent
if (-not $shouldUploadStatic -and -not $SkipStaticUpload) {
    $shouldUploadStatic = Test-FilesChangedSincePreviousCommit -Paths @('Backoffice/app/static')
    if ($shouldUploadStatic) {
        Write-Ok 'Static files changed in latest commit - will upload.'
    } else {
        Write-Ok 'No static file changes in latest commit - skipping static upload.'
    }
}

if ($ForceStaticUpload) {
    Write-Ok 'ForceStaticUpload enabled - will upload static assets.'
}

if ($shouldUploadStatic -and -not $SkipStaticUpload) {
    $connString = [Environment]::GetEnvironmentVariable('AZURE_STORAGE_CONNECTION_STRING')
    if ([string]::IsNullOrWhiteSpace($connString)) {
        Write-Warn 'AZURE_STORAGE_CONNECTION_STRING is not set - skipping static upload.'
        Write-Warn "Set it in the environment or $LocalEnvFile then re-run with -ForceStaticUpload."
    } elseif (-not (Test-Path -LiteralPath $StaticUploadScript)) {
        Write-Warn "Static upload script not found: $StaticUploadScript"
    } else {
        Write-Step "Upload static assets to blob container '$staticContainer'"
        $envMap = @{
            AZURE_STORAGE_CONNECTION_STRING = $connString
            STATIC_BLOB_CONTAINER           = $staticContainer
        }
        Invoke-BashScript -ScriptPath $StaticUploadScript -EnvVars $envMap
        Write-Ok 'Static assets uploaded.'
    }
}

Write-Step 'Deploy complete'
Write-Host "Environment : $EnvironmentLabel"
Write-Host "Web App     : $WebApp"
Write-Host "Image       : $imageTagSha (immutable)"
Write-Host "Git SHA     : $gitSha"
Write-Host "Verify      : GET /health/ready must report git_sha=$gitSha (this script does not smoke-test)"
Write-Host ''
Write-Host 'Tail logs:' -ForegroundColor Cyan
Write-Host "  az webapp log tail --name $WebApp --resource-group $ResourceGroup"
