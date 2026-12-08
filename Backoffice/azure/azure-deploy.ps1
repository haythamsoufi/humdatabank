# Azure Deployment Script for Humanitarian Databank
# PowerShell script to automate Azure resource creation and deployment
#
# LEGACY (OPS-14): this script provisions the original code-based (Oryx / ZIP / git push) App Service
# and the Azure resources around it. Production and staging now run the Docker image built by
# .github/workflows/deploy-to-webapp.yml (see docs/runbooks/deployment/azure-app-service.md). Use this
# script only to bootstrap a NEW environment's resources; do not use it to deploy code.
#
# SECRETS: generated with System.Security.Cryptography.RandomNumberGenerator (not Get-Random) using a
# URL-safe alphabet so the PostgreSQL password can be embedded in DATABASE_URL, and never printed.
# Pass -KeyVaultName <existing vault> to also store them in Azure Key Vault (recommended), then
# reference them from app settings with @Microsoft.KeyVault(SecretUri=...). Without it they are written
# to an owner-only file.
#
# USAGE: Run this script from the Backoffice/azure directory
#   cd Backoffice/azure
#   .\azure-deploy.ps1
#
# Or from the Backoffice directory:
#   .\azure\azure-deploy.ps1

param(
    [string]$ResourceGroup = "rg-ifrc-databank-prod",
    [string]$Location = "eastus",
    [string]$Environment = "production",
    [string]$KeyVaultName = $env:KEY_VAULT_NAME
)

# Cryptographically secure, URL-safe (A-Za-z0-9-_) secret of exactly $Length characters.
function New-UrlSafeSecret([int]$Length) {
    $bytes = New-Object byte[] ([int][Math]::Ceiling($Length * 3 / 4) + 3)
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $text = [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_').TrimEnd('=')
    return $text.Substring(0, $Length)
}

# Alphanumeric-only secret (API keys).
function New-AlphanumericSecret([int]$Length) {
    $text = ''
    while ($text.Length -lt $Length) { $text += (New-UrlSafeSecret 64) -replace '[^A-Za-z0-9]', '' }
    return $text.Substring(0, $Length)
}

# Color output functions
function Write-Success { Write-Host $args -ForegroundColor Green }
function Write-Info { Write-Host $args -ForegroundColor Cyan }
function Write-Warning { Write-Host $args -ForegroundColor Yellow }
function Write-Error { Write-Host $args -ForegroundColor Red }

Write-Info "=========================================="
Write-Info "Humanitarian Databank - Azure Deployment"
Write-Info "=========================================="
Write-Info ""

# Check if Azure CLI is installed
try {
    $azVersion = az --version
    Write-Success "✓ Azure CLI is installed"
} catch {
    Write-Error "✗ Azure CLI is not installed. Please install from: https://aka.ms/installazurecliwindows"
    exit 1
}

# Check if logged in to Azure
Write-Info "Checking Azure authentication..."
$account = az account show 2>$null
if (-not $account) {
    Write-Warning "Not logged in to Azure. Initiating login..."
    az login
    if ($LASTEXITCODE -ne 0) {
        Write-Error "✗ Azure login failed"
        exit 1
    }
}
Write-Success "✓ Authenticated with Azure"

# Display current subscription
$subscription = az account show --query name -o tsv
Write-Info "Current subscription: $subscription"
$confirm = Read-Host "Continue with this subscription? (y/n)"
if ($confirm -ne 'y') {
    Write-Info "Available subscriptions:"
    az account list --output table
    $subId = Read-Host "Enter subscription ID to use"
    az account set --subscription $subId
}

Write-Info ""
Write-Info "=========================================="
Write-Info "Configuration"
Write-Info "=========================================="
Write-Info "Resource Group: $ResourceGroup"
Write-Info "Location: $Location"
Write-Info "Environment: $Environment"
Write-Info ""

# Generate unique names
$timestamp = Get-Date -Format "yyyyMMdd"
$uniqueId = -join ((48..57) + (97..122) | Get-Random -Count 6 | ForEach-Object {[char]$_})

$postgresServer = "ifrc-databank-db-$Environment-$uniqueId"
$storageAccount = "ifrcstor$uniqueId"
$appServicePlan = "asp-ifrc-databank-$Environment"
$webAppName = "ifrc-databank-$Environment-$uniqueId"
$appInsights = "ai-ifrc-databank-$Environment"

Write-Info "Generated resource names:"
Write-Info "  PostgreSQL: $postgresServer"
Write-Info "  Storage: $storageAccount"
Write-Info "  App Service: $webAppName"
Write-Info ""

$confirm = Read-Host "Proceed with deployment? (y/n)"
if ($confirm -ne 'y') {
    Write-Warning "Deployment cancelled"
    exit 0
}

# Step 1: Create Resource Group
Write-Info ""
Write-Info "Step 1: Creating Resource Group..."
az group create --name $ResourceGroup --location $Location --output none
if ($LASTEXITCODE -eq 0) {
    Write-Success "✓ Resource Group created: $ResourceGroup"
} else {
    Write-Error "✗ Failed to create Resource Group"
    exit 1
}

# Step 2: Create PostgreSQL Server
Write-Info ""
Write-Info "Step 2: Creating PostgreSQL Flexible Server..."
Write-Warning "This may take 5-10 minutes..."

# Generate a strong, URL-safe password. PostgreSQL requires 3 of 4 character classes: regenerate until
# upper, lower and digit are all present.
do {
    $postgresPassword = New-UrlSafeSecret 32
} until ($postgresPassword -cmatch '[A-Z]' -and $postgresPassword -cmatch '[a-z]' -and $postgresPassword -match '[0-9]')
$postgresAdmin = "ifrcadmin"

az postgres flexible-server create `
    --resource-group $ResourceGroup `
    --name $postgresServer `
    --location $Location `
    --admin-user $postgresAdmin `
    --admin-password $postgresPassword `
    --sku-name Standard_B2ms `
    --tier Burstable `
    --version 15 `
    --storage-size 32 `
    --public-access "0.0.0.0" `
    --backup-retention 7 `
    --yes `
    --output none

if ($LASTEXITCODE -eq 0) {
    Write-Success "✓ PostgreSQL Server created: $postgresServer"
    Write-Success "  Admin: $postgresAdmin"
    Write-Info "  Password: generated (not displayed; see the credentials section at the end)"
} else {
    Write-Error "✗ Failed to create PostgreSQL Server"
    exit 1
}

# Create database
Write-Info "Creating database..."
az postgres flexible-server db create `
    --resource-group $ResourceGroup `
    --server-name $postgresServer `
    --database-name ifrc_databank `
    --output none

if ($LASTEXITCODE -eq 0) {
    Write-Success "✓ Database created: ifrc_databank"
}

# Configure firewall
Write-Info "Configuring firewall rules..."
az postgres flexible-server firewall-rule create `
    --resource-group $ResourceGroup `
    --name $postgresServer `
    --rule-name AllowAzureServices `
    --start-ip-address 0.0.0.0 `
    --end-ip-address 0.0.0.0 `
    --output none

Write-Success "✓ Firewall configured"

# Step 3: Create Storage Account
Write-Info ""
Write-Info "Step 3: Creating Storage Account..."
az storage account create `
    --name $storageAccount `
    --resource-group $ResourceGroup `
    --location $Location `
    --sku Standard_LRS `
    --kind StorageV2 `
    --output none

if ($LASTEXITCODE -eq 0) {
    Write-Success "✓ Storage Account created: $storageAccount"
}

# Create container
$storageConnectionString = az storage account show-connection-string `
    --name $storageAccount `
    --resource-group $ResourceGroup `
    --output tsv

az storage container create `
    --name uploads `
    --connection-string $storageConnectionString `
    --public-access off `
    --output none

Write-Success "✓ Storage container created: uploads"

# Create a public "static" container so Gunicorn never has to serve JS/CSS/images.
Write-Info "  Creating public 'static' blob container for static assets..."
az storage container create `
    --name static `
    --connection-string $storageConnectionString `
    --public-access blob `
    --output none

Write-Success "✓ Storage container created: static (public read)"

Write-Info "  Uploading static assets with immutable cache headers..."
$staticSrc = Join-Path $PSScriptRoot "..\app\static"
if (Test-Path $staticSrc) {
    az storage blob upload-batch `
        --account-name $storageAccount `
        --destination static `
        --source $staticSrc `
        --content-cache-control "max-age=31536000, public, immutable" `
        --overwrite `
        --output none
    Write-Success "✓ Static assets uploaded"
} else {
    Write-Warning "  ⚠ Static source not found at $staticSrc — upload skipped. Run manually after deployment."
}

$staticBlobUrl = "https://$storageAccount.blob.core.windows.net/static"
Write-Success "✓ Static CDN URL: $staticBlobUrl"

# Step 4: Create App Service Plan
Write-Info ""
Write-Info "Step 4: Creating App Service Plan..."
az appservice plan create `
    --name $appServicePlan `
    --resource-group $ResourceGroup `
    --location $Location `
    --is-linux `
    --sku P1v3 `
    --output none

if ($LASTEXITCODE -eq 0) {
    Write-Success "✓ App Service Plan created: $appServicePlan"
}

# Step 5: Create Web App
Write-Info ""
Write-Info "Step 5: Creating Web App..."
az webapp create `
    --resource-group $ResourceGroup `
    --plan $appServicePlan `
    --name $webAppName `
    --runtime "PYTHON:3.11" `
    --output none

if ($LASTEXITCODE -eq 0) {
    Write-Success "✓ Web App created: $webAppName"
}

# Step 6: Create Application Insights
Write-Info ""
Write-Info "Step 6: Creating Application Insights..."
az monitor app-insights component create `
    --app $appInsights `
    --location $Location `
    --resource-group $ResourceGroup `
    --application-type web `
    --output none

if ($LASTEXITCODE -eq 0) {
    Write-Success "✓ Application Insights created: $appInsights"
}

# instrumentationKey is often blank on workspace-based resources. The exporter needs the
# full connection string (InstrumentationKey + IngestionEndpoint). Pass it via a JSON
# file: az splits ';' inside --settings values and would drop the endpoint.
$appInsightsConnectionString = az monitor app-insights component show `
    --app $appInsights `
    --resource-group $ResourceGroup `
    --query connectionString `
    --output tsv
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($appInsightsConnectionString)) {
    Write-Error "✗ Application Insights connectionString is empty."
    exit 1
}
$appInsightsConnectionString = $appInsightsConnectionString.Trim()
if ($appInsightsConnectionString -notmatch 'InstrumentationKey=[0-9a-fA-F-]{36}' -or $appInsightsConnectionString -notmatch 'IngestionEndpoint=https://') {
    Write-Error "✗ Application Insights connection string is missing InstrumentationKey or IngestionEndpoint."
    exit 1
}

# Step 7: Configure Web App Settings
Write-Info ""
Write-Info "Step 7: Configuring Web App Settings..."

# Generate SECRET_KEY (48 chars, URL-safe) and API_KEY (40 chars, alphanumeric) with a CSPRNG
$secretKey = New-UrlSafeSecret 48
$apiKey = New-AlphanumericSecret 40

# Build DATABASE_URL
$databaseUrl = "postgresql+psycopg2://${postgresAdmin}:${postgresPassword}@${postgresServer}.postgres.database.azure.com:5432/ifrc_databank?sslmode=require"

# UPLOAD_FOLDER is local scratch for the non-root image (uid 10001). Blob uploads use
# AZURE_STORAGE_CONNECTION_STRING / AZURE_STORAGE_CONTAINER. /home/site/wwwroot/uploads
# crash-loops that image because uid 10001 cannot create /home/site.

az webapp config appsettings set `
    --resource-group $ResourceGroup `
    --name $webAppName `
    --settings `
        FLASK_CONFIG="production" `
        FLASK_APP="run:app" `
        SECRET_KEY="$secretKey" `
        DATABASE_URL="$databaseUrl" `
        API_KEY="$apiKey" `
        SCM_DO_BUILD_DURING_DEPLOYMENT="true" `
        ENABLE_ORYX_BUILD="true" `
        POST_BUILD_COMMAND="npm install && npm run build:css" `
        WEBSITES_PORT="5000" `
        UPLOAD_FOLDER="/data/uploads" `
        AZURE_STORAGE_CONNECTION_STRING="$storageConnectionString" `
        AZURE_STORAGE_CONTAINER="uploads" `
        BASE_URL="https://$webAppName.azurewebsites.net" `
        SECURITY_HEADERS_ENABLED="true" `
        SQLALCHEMY_POOL_SIZE="10" `
        SQLALCHEMY_MAX_OVERFLOW="20" `
        WEB_CONCURRENCY="4" `
        STATIC_CDN_URL="$staticBlobUrl" `
    --output none

$aiSettingsFile = Join-Path $env:TEMP "appinsights-$webAppName.json"
try {
    @{ APPLICATIONINSIGHTS_CONNECTION_STRING = $appInsightsConnectionString } | ConvertTo-Json | Set-Content -Path $aiSettingsFile -Encoding utf8
    az webapp config appsettings set `
        --resource-group $ResourceGroup `
        --name $webAppName `
        --settings "@$aiSettingsFile" `
        --output none
    if ($LASTEXITCODE -ne 0) {
        Write-Error "✗ Failed to set APPLICATIONINSIGHTS_CONNECTION_STRING"
        exit 1
    }
} finally {
    if (Test-Path $aiSettingsFile) { Remove-Item $aiSettingsFile -Force }
}

Write-Success "✓ App Settings configured"

# Configure general settings
Write-Info "Configuring general settings..."
az webapp config set `
    --resource-group $ResourceGroup `
    --name $webAppName `
    --always-on true `
    --http20-enabled true `
    --min-tls-version "1.2" `
    --ftps-state Disabled `
    --startup-file "startup.sh" `
    --output none

az webapp update `
    --resource-group $ResourceGroup `
    --name $webAppName `
    --client-affinity-enabled false `
    --output none

Write-Success "✓ General settings configured"

# Step 8: Summary
Write-Info ""
Write-Info "=========================================="
Write-Success "Deployment Complete!"
Write-Info "=========================================="
Write-Info ""
Write-Info "Resources created:"
Write-Info "  Resource Group: $ResourceGroup"
Write-Info "  PostgreSQL Server: $postgresServer"
Write-Info "  Database: ifrc_databank"
Write-Info "  Storage Account: $storageAccount"
Write-Info "  App Service Plan: $appServicePlan"
Write-Info "  Web App: $webAppName"
Write-Info "  Application Insights: $appInsights"
Write-Info ""
Write-Info "Web App URL: https://$webAppName.azurewebsites.net"
Write-Info ""
Write-Warning "=========================================="
Write-Warning "Credentials were generated but are NOT shown here."
Write-Warning "They are written to a private file / Key Vault below."
Write-Warning "=========================================="
Write-Info ""
Write-Info "Next steps:"
Write-Info "1. Configure additional settings (email, AI keys, etc.) in Azure Portal"
Write-Info "2. Migrate your database using pg_restore"
Write-Info "3. Deploy your application from Backoffice directory:"
Write-Info "   cd .. (to Backoffice root)"
Write-Info "   git push azure main:master"
Write-Info "4. Create admin user: set ENABLE_SSH=true on the app, then 'az webapp ssh' and run 'flask create-admin' (see docs/runbooks/operations/container-ssh-access.md); unset ENABLE_SSH afterwards"
Write-Info ""
Write-Info "For detailed instructions, see docs/runbooks/deployment/azure-app-service.md"
Write-Info ""

# Store credentials. Preferred: Azure Key Vault (an existing vault you can write to).
if ($KeyVaultName) {
    Write-Info "Storing secrets in Key Vault '$KeyVaultName'..."
    $vaultSecrets = [ordered]@{
        "$webAppName-postgres-password" = $postgresPassword
        "$webAppName-secret-key"        = $secretKey
        "$webAppName-api-key"           = $apiKey
        "$webAppName-database-url"      = $databaseUrl
    }
    $vaultOk = $true
    foreach ($name in $vaultSecrets.Keys) {
        # The value goes through an owner-only temp file so it never appears in the process list.
        $tmp = [System.IO.Path]::GetTempFileName()
        try {
            icacls $tmp /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
            [System.IO.File]::WriteAllText($tmp, [string]$vaultSecrets[$name])
            az keyvault secret set --vault-name $KeyVaultName --name $name --file $tmp --encoding utf-8 --output none
            if ($LASTEXITCODE -ne 0) { $vaultOk = $false }
        } finally {
            Remove-Item $tmp -Force -ErrorAction SilentlyContinue
        }
    }
    if ($vaultOk) {
        Write-Success "Secrets stored in Key Vault '$KeyVaultName' (names prefixed with '$webAppName-')."
    } else {
        Write-Error "Could not write every secret to Key Vault '$KeyVaultName' - falling back to the local credentials file."
    }
    Write-Info "Next: enable a managed identity on the Web App, grant it 'Key Vault Secrets User', then replace the plain app settings"
    Write-Info "with Key Vault references:  SECRET_KEY=@Microsoft.KeyVault(SecretUri=https://$KeyVaultName.vault.azure.net/secrets/$webAppName-secret-key/)"
} else {
    Write-Warning "-KeyVaultName / KEY_VAULT_NAME is not set: secrets will only be saved to a local file. Prefer Azure Key Vault (see header)."
}

# Local fallback file: owner-read/write only, secrets never echoed to the terminal.
$credsFile = "azure-credentials-$timestamp.txt"
@"
========================================
Azure Deployment Credentials
Generated: $(Get-Date)
========================================

Resource Group: $ResourceGroup
Location: $Location

PostgreSQL Server: $postgresServer
PostgreSQL Admin: $postgresAdmin
PostgreSQL Password: $postgresPassword
Database Name: ifrc_databank
Connection String: $databaseUrl

Web App: $webAppName
Web App URL: https://$webAppName.azurewebsites.net

SECRET_KEY: $secretKey
API_KEY: $apiKey

Application Insights connection string: $appInsightsConnectionString

Storage Account: $storageAccount

========================================
KEEP THIS FILE SECURE AND PRIVATE!
Move these values to Azure Key Vault, then delete this file.
========================================
"@ | Out-File -FilePath $credsFile -Encoding UTF8
icacls $credsFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null

Write-Success "Credentials saved to: $credsFile (owner-only)"
Write-Warning "Move them to Azure Key Vault and delete this file (it is also gitignored via azure-credentials-*.txt)."
