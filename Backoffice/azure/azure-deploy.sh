#!/bin/bash
# Azure Deployment Script for Humanitarian Databank
# Bash script to automate Azure resource creation and deployment
#
# LEGACY (OPS-14): this script provisions the original code-based (Oryx / ZIP / git push) App Service
# and the Azure resources around it. Production and staging now run the Docker image built by
# .github/workflows/deploy-to-webapp.yml (see docs/runbooks/deployment/azure-app-service.md). Use this
# script only to bootstrap a NEW environment's resources; do not use it to deploy code.
#
# SECRETS: generated with openssl (cryptographically secure, URL-safe alphabet so the PostgreSQL
# password can be embedded in DATABASE_URL), never printed to the terminal. Set KEY_VAULT_NAME to also
# store them in an existing Azure Key Vault (recommended), then reference them from app settings with
# @Microsoft.KeyVault(SecretUri=...). Without KEY_VAULT_NAME they go to a 0600 file only.
#
# USAGE: Run this script from the Backoffice/azure directory
#   cd Backoffice/azure
#   chmod +x azure-deploy.sh
#   ./azure-deploy.sh
#
# Or from the Backoffice directory:
#   chmod +x azure/azure-deploy.sh
#   ./azure/azure-deploy.sh

set -e  # Exit on error

# Default parameters (can be overridden)
RESOURCE_GROUP="${1:-rg-ifrc-databank-prod}"
LOCATION="${2:-eastus}"
ENVIRONMENT="${3:-production}"

# Color output functions
print_success() { echo -e "\033[0;32m$*\033[0m"; }
print_info() { echo -e "\033[0;36m$*\033[0m"; }
print_warning() { echo -e "\033[0;33m$*\033[0m"; }
print_error() { echo -e "\033[0;31m$*\033[0m"; }

print_info "=========================================="
print_info "Humanitarian Databank - Azure Deployment"
print_info "=========================================="
echo ""

# Check if Azure CLI is installed
if ! command -v az &> /dev/null; then
    print_error "✗ Azure CLI is not installed."
    print_info "Install from: https://docs.microsoft.com/cli/azure/install-azure-cli"
    exit 1
fi
print_success "✓ Azure CLI is installed"

# Check if logged in to Azure
if ! az account show &> /dev/null; then
    print_warning "Not logged in to Azure. Initiating login..."
    az login
    if [ $? -ne 0 ]; then
        print_error "✗ Azure login failed"
        exit 1
    fi
fi
print_success "✓ Authenticated with Azure"

# Display current subscription
SUBSCRIPTION=$(az account show --query name -o tsv)
print_info "Current subscription: $SUBSCRIPTION"
read -p "Continue with this subscription? (y/n) " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    print_info "Available subscriptions:"
    az account list --output table
    read -p "Enter subscription ID to use: " SUB_ID
    az account set --subscription "$SUB_ID"
fi

echo ""
print_info "=========================================="
print_info "Configuration"
print_info "=========================================="
print_info "Resource Group: $RESOURCE_GROUP"
print_info "Location: $LOCATION"
print_info "Environment: $ENVIRONMENT"
echo ""

# Generate unique names
TIMESTAMP=$(date +%Y%m%d)
UNIQUE_ID=$(cat /dev/urandom | tr -dc 'a-z0-9' | fold -w 6 | head -n 1)

POSTGRES_SERVER="ifrc-databank-db-$ENVIRONMENT-$UNIQUE_ID"
STORAGE_ACCOUNT="ifrcstor${UNIQUE_ID}"
APP_SERVICE_PLAN="asp-ifrc-databank-$ENVIRONMENT"
WEBAPP_NAME="ifrc-databank-$ENVIRONMENT-$UNIQUE_ID"
APPINSIGHTS_NAME="ai-ifrc-databank-$ENVIRONMENT"

print_info "Generated resource names:"
print_info "  PostgreSQL: $POSTGRES_SERVER"
print_info "  Storage: $STORAGE_ACCOUNT"
print_info "  App Service: $WEBAPP_NAME"
echo ""

read -p "Proceed with deployment? (y/n) " -n 1 -r
echo
if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    print_warning "Deployment cancelled"
    exit 0
fi

# Step 1: Create Resource Group
echo ""
print_info "Step 1: Creating Resource Group..."
az group create --name "$RESOURCE_GROUP" --location "$LOCATION" --output none
if [ $? -eq 0 ]; then
    print_success "✓ Resource Group created: $RESOURCE_GROUP"
else
    print_error "✗ Failed to create Resource Group"
    exit 1
fi

# Step 2: Create PostgreSQL Server
echo ""
print_info "Step 2: Creating PostgreSQL Flexible Server..."
print_warning "This may take 5-10 minutes..."

# Generate a strong, URL-safe password (A-Za-z0-9-_). PostgreSQL requires 3 of 4 character classes:
# regenerate until upper, lower and digit are all present.
gen_urlsafe() { openssl rand -base64 "$(( $1 * 3 / 4 + 3 ))" | tr '+/' '-_' | tr -d '=\n' | cut -c1-"$1"; }
POSTGRES_PASSWORD="$(gen_urlsafe 32)"
until [[ "$POSTGRES_PASSWORD" =~ [A-Z] && "$POSTGRES_PASSWORD" =~ [a-z] && "$POSTGRES_PASSWORD" =~ [0-9] ]]; do
    POSTGRES_PASSWORD="$(gen_urlsafe 32)"
done
POSTGRES_ADMIN="ifrcadmin"

az postgres flexible-server create \
    --resource-group "$RESOURCE_GROUP" \
    --name "$POSTGRES_SERVER" \
    --location "$LOCATION" \
    --admin-user "$POSTGRES_ADMIN" \
    --admin-password "$POSTGRES_PASSWORD" \
    --sku-name Standard_B2ms \
    --tier Burstable \
    --version 15 \
    --storage-size 32 \
    --public-access 0.0.0.0 \
    --backup-retention 7 \
    --yes \
    --output none

if [ $? -eq 0 ]; then
    print_success "✓ PostgreSQL Server created: $POSTGRES_SERVER"
    print_success "  Admin: $POSTGRES_ADMIN"
    print_info "  Password: generated (not displayed; see the credentials section at the end)"
else
    print_error "✗ Failed to create PostgreSQL Server"
    exit 1
fi

# Create database
print_info "Creating database..."
az postgres flexible-server db create \
    --resource-group "$RESOURCE_GROUP" \
    --server-name "$POSTGRES_SERVER" \
    --database-name ifrc_databank \
    --output none

if [ $? -eq 0 ]; then
    print_success "✓ Database created: ifrc_databank"
fi

# Configure firewall
print_info "Configuring firewall rules..."
az postgres flexible-server firewall-rule create \
    --resource-group "$RESOURCE_GROUP" \
    --name "$POSTGRES_SERVER" \
    --rule-name AllowAzureServices \
    --start-ip-address 0.0.0.0 \
    --end-ip-address 0.0.0.0 \
    --output none

print_success "✓ Firewall configured"

# Step 3: Create Storage Account
echo ""
print_info "Step 3: Creating Storage Account..."
az storage account create \
    --name "$STORAGE_ACCOUNT" \
    --resource-group "$RESOURCE_GROUP" \
    --location "$LOCATION" \
    --sku Standard_LRS \
    --kind StorageV2 \
    --output none

if [ $? -eq 0 ]; then
    print_success "✓ Storage Account created: $STORAGE_ACCOUNT"
fi

# Create container
STORAGE_CONNECTION_STRING=$(az storage account show-connection-string \
    --name "$STORAGE_ACCOUNT" \
    --resource-group "$RESOURCE_GROUP" \
    --output tsv)

az storage container create \
    --name uploads \
    --connection-string "$STORAGE_CONNECTION_STRING" \
    --public-access off \
    --output none

print_success "✓ Storage container created: uploads"

# Create a public "static" container for JS/CSS/images so Gunicorn never
# has to serve them.  Static files are served directly from Azure Blob Storage
# (optionally fronted by Azure CDN), which eliminates the 504 Gateway Timeouts
# that occur when all Gunicorn workers are busy with slow HTML requests.
print_info "  Creating public 'static' blob container..."
az storage container create \
    --name static \
    --connection-string "$STORAGE_CONNECTION_STRING" \
    --public-access blob \
    --output none

print_success "✓ Storage container created: static (public read)"
print_info "  Uploading static assets with immutable cache headers..."

# Upload all files from app/static/ into the 'static' blob container.
# The ?v=<ASSET_VERSION> cache-buster means files can be cached indefinitely —
# any content change ships a new ASSET_VERSION which creates a new URL.
STATIC_SRC="$(dirname "$0")/../app/static"
if [ -d "$STATIC_SRC" ]; then
    az storage blob upload-batch \
        --account-name "$STORAGE_ACCOUNT" \
        --destination static \
        --source "$STATIC_SRC" \
        --content-cache-control "max-age=31536000, public, immutable" \
        --overwrite \
        --output none
    print_success "✓ Static assets uploaded to blob container"
else
    print_warning "  ⚠ Static source directory not found at $STATIC_SRC — upload skipped"
    print_warning "  Run manually: az storage blob upload-batch --account-name $STORAGE_ACCOUNT --destination static --source <path-to>/app/static/ --content-cache-control 'max-age=31536000, public, immutable' --overwrite"
fi

STATIC_BLOB_URL="https://${STORAGE_ACCOUNT}.blob.core.windows.net/static"
print_success "✓ Static CDN URL: $STATIC_BLOB_URL"
print_info "  Set this as the STATIC_CDN_URL app setting to route static traffic away from Gunicorn."

# Step 4: Create App Service Plan
echo ""
print_info "Step 4: Creating App Service Plan..."
az appservice plan create \
    --name "$APP_SERVICE_PLAN" \
    --resource-group "$RESOURCE_GROUP" \
    --location "$LOCATION" \
    --is-linux \
    --sku P1v3 \
    --output none

if [ $? -eq 0 ]; then
    print_success "✓ App Service Plan created: $APP_SERVICE_PLAN"
fi

# Step 5: Create Web App
echo ""
print_info "Step 5: Creating Web App..."
az webapp create \
    --resource-group "$RESOURCE_GROUP" \
    --plan "$APP_SERVICE_PLAN" \
    --name "$WEBAPP_NAME" \
    --runtime "PYTHON:3.11" \
    --output none

if [ $? -eq 0 ]; then
    print_success "✓ Web App created: $WEBAPP_NAME"
fi

# Step 6: Create Application Insights
echo ""
print_info "Step 6: Creating Application Insights..."
az monitor app-insights component create \
    --app "$APPINSIGHTS_NAME" \
    --location "$LOCATION" \
    --resource-group "$RESOURCE_GROUP" \
    --application-type web \
    --output none

if [ $? -eq 0 ]; then
    print_success "✓ Application Insights created: $APPINSIGHTS_NAME"
fi

# instrumentationKey is often blank on workspace-based resources. The exporter needs the
# full connection string (InstrumentationKey + IngestionEndpoint). Pass it via a JSON
# file: az splits ';' inside --settings values and would drop the endpoint.
APPINSIGHTS_CONNECTION_STRING=$(az monitor app-insights component show \
    --app "$APPINSIGHTS_NAME" \
    --resource-group "$RESOURCE_GROUP" \
    --query connectionString \
    --output tsv | tr -d '\r')

if [ -z "$APPINSIGHTS_CONNECTION_STRING" ]; then
    print_error "✗ Application Insights connectionString is empty."
    exit 1
fi
if ! printf '%s' "$APPINSIGHTS_CONNECTION_STRING" | grep -Eq 'InstrumentationKey=[0-9a-fA-F-]{36}' \
    || ! printf '%s' "$APPINSIGHTS_CONNECTION_STRING" | grep -Eq 'IngestionEndpoint=https://' \
    || ! printf '%s' "$APPINSIGHTS_CONNECTION_STRING" | grep -Eq '^[A-Za-z0-9=;:/._-]+$'; then
    print_error "✗ Application Insights connection string is missing InstrumentationKey or IngestionEndpoint."
    exit 1
fi

# Step 7: Configure Web App Settings
echo ""
print_info "Step 7: Configuring Web App Settings..."

# Generate SECRET_KEY (48 chars, URL-safe) and API_KEY (40 chars, alphanumeric) from openssl
if ! declare -F gen_urlsafe >/dev/null; then
    gen_urlsafe() { openssl rand -base64 "$(( $1 * 3 / 4 + 3 ))" | tr '+/' '-_' | tr -d '=\n' | cut -c1-"$1"; }
fi
SECRET_KEY="$(gen_urlsafe 48)"
API_KEY="$(openssl rand -base64 64 | tr -dc 'A-Za-z0-9' | cut -c1-40)"

# Build DATABASE_URL
DATABASE_URL="postgresql+psycopg2://${POSTGRES_ADMIN}:${POSTGRES_PASSWORD}@${POSTGRES_SERVER}.postgres.database.azure.com:5432/ifrc_databank?sslmode=require"

az webapp config appsettings set \
    --resource-group "$RESOURCE_GROUP" \
    --name "$WEBAPP_NAME" \
    --settings \
        FLASK_CONFIG="production" \
        FLASK_APP="run:app" \
        SECRET_KEY="$SECRET_KEY" \
        DATABASE_URL="$DATABASE_URL" \
        API_KEY="$API_KEY" \
        SCM_DO_BUILD_DURING_DEPLOYMENT="true" \
        ENABLE_ORYX_BUILD="true" \
        POST_BUILD_COMMAND="npm install && npm run build:css" \
        WEBSITES_PORT="5000" \
        UPLOAD_FOLDER="/home/site/wwwroot/uploads" \
        AZURE_STORAGE_CONNECTION_STRING="$STORAGE_CONNECTION_STRING" \
        AZURE_STORAGE_CONTAINER="uploads" \
        BASE_URL="https://$WEBAPP_NAME.azurewebsites.net" \
        SECURITY_HEADERS_ENABLED="true" \
        SQLALCHEMY_POOL_SIZE="10" \
        SQLALCHEMY_MAX_OVERFLOW="20" \
        WEB_CONCURRENCY="4" \
        STATIC_CDN_URL="$STATIC_BLOB_URL" \
    --output none

AI_SETTINGS="$(mktemp)"
cleanup_ai_settings() { rm -f "$AI_SETTINGS"; }
trap cleanup_ai_settings EXIT
printf '{"APPLICATIONINSIGHTS_CONNECTION_STRING":"%s"}\n' "$APPINSIGHTS_CONNECTION_STRING" > "$AI_SETTINGS"
az webapp config appsettings set \
    --resource-group "$RESOURCE_GROUP" \
    --name "$WEBAPP_NAME" \
    --settings "@$AI_SETTINGS" \
    --output none
cleanup_ai_settings
trap - EXIT

print_success "✓ App Settings configured"

# Configure general settings
print_info "Configuring general settings..."
az webapp config set \
    --resource-group "$RESOURCE_GROUP" \
    --name "$WEBAPP_NAME" \
    --always-on true \
    --http20-enabled true \
    --min-tls-version "1.2" \
    --ftps-state Disabled \
    --startup-file "startup.sh" \
    --output none

az webapp update \
    --resource-group "$RESOURCE_GROUP" \
    --name "$WEBAPP_NAME" \
    --client-affinity-enabled false \
    --output none

print_success "✓ General settings configured"

# Step 8: Summary
echo ""
print_info "=========================================="
print_success "Deployment Complete!"
print_info "=========================================="
echo ""
print_info "Resources created:"
print_info "  Resource Group: $RESOURCE_GROUP"
print_info "  PostgreSQL Server: $POSTGRES_SERVER"
print_info "  Database: ifrc_databank"
print_info "  Storage Account: $STORAGE_ACCOUNT"
print_info "  App Service Plan: $APP_SERVICE_PLAN"
print_info "  Web App: $WEBAPP_NAME"
print_info "  Application Insights: $APPINSIGHTS_NAME"
echo ""
print_info "Web App URL: https://$WEBAPP_NAME.azurewebsites.net"
echo ""
print_warning "=========================================="
print_warning "Credentials were generated but are NOT shown here."
print_warning "They are written to a private file / Key Vault below."
print_warning "=========================================="
echo ""
print_info "Next steps:"
print_info "1. Configure additional settings (email, AI keys, etc.) in Azure Portal"
print_info "2. Migrate your database using pg_restore"
print_info "3. Deploy your application from Backoffice directory:"
print_info "   cd .. (to Backoffice root)"
print_info "   git push azure main:master"
print_info "4. Create admin user: set ENABLE_SSH=true on the app, then 'az webapp ssh' and run 'flask create-admin' (see docs/runbooks/operations/container-ssh-access.md); unset ENABLE_SSH afterwards"
echo ""
print_info "For detailed instructions, see docs/runbooks/deployment/azure-app-service.md"
echo ""

# Store credentials. Preferred: Azure Key Vault (set KEY_VAULT_NAME to an existing vault you can write to).
if [ -n "${KEY_VAULT_NAME:-}" ]; then
    print_info "Storing secrets in Key Vault '$KEY_VAULT_NAME'..."
    store_secret() {
        # value goes through stdin so it never appears in the process list
        printf '%s' "$2" | az keyvault secret set --vault-name "$KEY_VAULT_NAME" --name "$1" \
            --file /dev/stdin --encoding utf-8 --output none
    }
    store_secret "$WEBAPP_NAME-postgres-password" "$POSTGRES_PASSWORD" &&
    store_secret "$WEBAPP_NAME-secret-key" "$SECRET_KEY" &&
    store_secret "$WEBAPP_NAME-api-key" "$API_KEY" &&
    store_secret "$WEBAPP_NAME-database-url" "$DATABASE_URL" &&
        print_success "Secrets stored in Key Vault '$KEY_VAULT_NAME' (names prefixed with '$WEBAPP_NAME-')." ||
        print_error "Could not write to Key Vault '$KEY_VAULT_NAME' - falling back to the local credentials file."
    print_info "Next: enable a managed identity on the Web App, grant it 'Key Vault Secrets User', then replace the plain app settings"
    print_info "with Key Vault references:  SECRET_KEY=@Microsoft.KeyVault(SecretUri=https://$KEY_VAULT_NAME.vault.azure.net/secrets/$WEBAPP_NAME-secret-key/)"
else
    print_warning "KEY_VAULT_NAME is not set: secrets will only be saved to a local file. Prefer Azure Key Vault (see header)."
fi

# Local fallback file: owner-read/write only, secrets never echoed to the terminal.
CREDS_FILE="azure-credentials-$TIMESTAMP.txt"
(umask 077 && : > "$CREDS_FILE")
cat > "$CREDS_FILE" << EOF
========================================
Azure Deployment Credentials
Generated: $(date)
========================================

Resource Group: $RESOURCE_GROUP
Location: $LOCATION

PostgreSQL Server: $POSTGRES_SERVER
PostgreSQL Admin: $POSTGRES_ADMIN
PostgreSQL Password: $POSTGRES_PASSWORD
Database Name: ifrc_databank
Connection String: $DATABASE_URL

Web App: $WEBAPP_NAME
Web App URL: https://$WEBAPP_NAME.azurewebsites.net

SECRET_KEY: $SECRET_KEY
API_KEY: $API_KEY

Application Insights connection string: $APPINSIGHTS_CONNECTION_STRING

Storage Account: $STORAGE_ACCOUNT

========================================
KEEP THIS FILE SECURE AND PRIVATE!
Move these values to Azure Key Vault, then delete this file.
========================================
EOF

print_success "Credentials saved to: $CREDS_FILE (mode 600)"
print_warning "Move them to Azure Key Vault and delete this file (it is also gitignored via azure-credentials-*.txt)."
