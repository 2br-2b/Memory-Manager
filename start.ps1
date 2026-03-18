# ?? MemoryWeave start.ps1 ?????????????????????????????????????????????????????
# Sets up .env (interactive wizard on first run) and starts the Docker stack.
# PowerShell equivalent of start.sh — works on Windows 10/11.
#
# Usage:  .\start.ps1
# Requires: Docker Desktop with Compose v2

#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

# ?? Colour helpers ????????????????????????????????????????????????????????????
function Write-Info    { param([string]$Msg) Write-Host $Msg }
function Write-Success { param([string]$Msg) Write-Host $Msg -ForegroundColor Green }
function Write-Warn    { param([string]$Msg) Write-Host $Msg -ForegroundColor Yellow }
function Write-Err     { param([string]$Msg) Write-Host $Msg -ForegroundColor Red }

# ?? Preflight checks ?????????????????????????????????????????????????????????
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Err "docker is not installed or not in PATH."
    Write-Err "Install Docker Desktop: https://docs.docker.com/get-docker/"
    exit 1
}

# Test for Compose v2 (docker compose, not docker-compose)
$composeTest = docker compose version 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Err "'docker compose' (v2) is not available."
    Write-Err "Update Docker Desktop, or install the compose plugin:"
    Write-Err "  https://docs.docker.com/compose/install/"
    exit 1
}

# ?? Helper: generate a random token ??????????????????????????????????????????
function New-Token {
    param([string]$Prefix = "mw")
    $bytes = New-Object byte[] 16
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $hex = [System.BitConverter]::ToString($bytes) -replace '-', ''
    return "$Prefix-$($hex.ToLower())"
}

# ?? Helper: set/replace a key=value line in .env ?????????????????????????????
function Set-EnvValue {
    param([string]$Key, [string]$Val)
    $content = Get-Content .env -Raw
    # Match commented or uncommented version of the key
    if ($content -match "(?m)^#?${Key}=") {
        $content = $content -replace "(?m)^#?${Key}=.*", "${Key}=${Val}"
    } else {
        $content = $content.TrimEnd() + "`n${Key}=${Val}`n"
    }
    Set-Content .env $content -NoNewline
}

# ?? Setup wizard ?????????????????????????????????????????????????????????????
if (-not (Test-Path ".env")) {
    if (-not (Test-Path ".env.example")) {
        Write-Err ".env.example not found. Are you running this from the repo root?"
        exit 1
    }

    Write-Info ""
    Write-Info "MemoryWeave first-run setup"
    Write-Info "?????????????????????????????????????????????????????????"
    Write-Info "This wizard will write a .env file for you. You can edit it"
    Write-Info "afterwards and re-run .\start.ps1 at any time."
    Write-Info ""

    # ?? Step 1: LLM backend ???????????????????????????????????????????????????
    Write-Info "Which LLM backend should MemoryWeave use for its internal pipeline"
    Write-Info "(extraction, tagging, contradiction detection)?"
    Write-Info ""
    Write-Info "  1) Ollama (local, free — recommended for homelab)"
    Write-Info "  2) OpenAI"
    Write-Info "  3) Anthropic"
    Write-Info "  4) Groq (fast, generous free tier)"
    Write-Info "  5) OpenRouter"
    Write-Info "  6) Other (enter manually)"
    Write-Info ""
    $llmChoice = Read-Host "Choice [1]"
    if ([string]::IsNullOrWhiteSpace($llmChoice)) { $llmChoice = "1" }

    $llmModel      = ""
    $llmApiBase    = ""
    $llmApiKeyVar      = ""
    $llmApiKeyVal      = ""
    $useOllama         = $false
    $useOllamaDocker   = $false

    switch ($llmChoice) {
        "1" {
            $useOllama = $true
            $llmModel = Read-Host "Ollama model [ollama/mistral:7b-instruct]"
            if ([string]::IsNullOrWhiteSpace($llmModel)) { $llmModel = "ollama/mistral:7b-instruct" }

            Write-Info ""
            Write-Info "Where is Ollama running?"
            Write-Info "  1) On this machine (native install) — I start Ollama myself"
            Write-Info "  2) Inside Docker Compose — let the stack manage it"
            Write-Info ""
            $ollamaHostChoice = Read-Host "Choice [1]"
            if ([string]::IsNullOrWhiteSpace($ollamaHostChoice)) { $ollamaHostChoice = "1" }

            if ($ollamaHostChoice -eq "2") {
                $useOllamaDocker = $true
                $llmApiBase = "http://localhost:11434"  # docker-compose overrides to http://ollama:11434
            } else {
                $useOllamaDocker = $false
                $llmApiBase = Read-Host "Ollama URL [http://localhost:11434]"
                if ([string]::IsNullOrWhiteSpace($llmApiBase)) { $llmApiBase = "http://localhost:11434" }
                Write-Warn ""
                Write-Warn "Note: when running in Docker, the MemoryWeave container needs to reach"
                Write-Warn "your host's Ollama. On Docker Desktop use http://host.docker.internal:11434."
                Write-Warn "Update MEMORYWEAVE_PIPELINE_LLM__API_BASE in .env if needed."
            }
        }
        "2" {
            $llmModel = Read-Host "OpenAI model [openai/gpt-4o-mini]"
            if ([string]::IsNullOrWhiteSpace($llmModel)) { $llmModel = "openai/gpt-4o-mini" }
            $llmApiBase = ""
            $llmApiKeyVar = "OPENAI_API_KEY"
            Write-Warn ""
            Write-Warn "This key will be stored in plaintext in .env — do not commit that file."
            $llmApiKeyVal = Read-Host "OpenAI API key (sk-...)"
        }
        "3" {
            $llmModel = Read-Host "Anthropic model [anthropic/claude-haiku-4-5]"
            if ([string]::IsNullOrWhiteSpace($llmModel)) { $llmModel = "anthropic/claude-haiku-4-5" }
            $llmApiBase = ""
            $llmApiKeyVar = "ANTHROPIC_API_KEY"
            Write-Warn ""
            Write-Warn "This key will be stored in plaintext in .env — do not commit that file."
            $llmApiKeyVal = Read-Host "Anthropic API key (sk-ant-...)"
        }
        "4" {
            $llmModel = Read-Host "Groq model [groq/llama-3.1-8b-instant]"
            if ([string]::IsNullOrWhiteSpace($llmModel)) { $llmModel = "groq/llama-3.1-8b-instant" }
            $llmApiBase = ""
            $llmApiKeyVar = "GROQ_API_KEY"
            Write-Warn ""
            Write-Warn "This key will be stored in plaintext in .env — do not commit that file."
            $llmApiKeyVal = Read-Host "Groq API key (gsk_...)"
        }
        "5" {
            $llmModel = Read-Host "OpenRouter model [openrouter/meta-llama/llama-3.1-8b-instruct]"
            if ([string]::IsNullOrWhiteSpace($llmModel)) { $llmModel = "openrouter/meta-llama/llama-3.1-8b-instruct" }
            $llmApiBase = ""
            $llmApiKeyVar = "OPENROUTER_API_KEY"
            Write-Warn ""
            Write-Warn "This key will be stored in plaintext in .env — do not commit that file."
            $llmApiKeyVal = Read-Host "OpenRouter API key"
        }
        "6" {
            $llmModel     = Read-Host "LiteLLM model string (e.g. openai/gpt-4o)"
            $llmApiBase   = Read-Host "API base URL (leave blank for cloud providers)"
            Write-Warn ""
            Write-Warn "This key will be stored in plaintext in .env — do not commit that file."
            $llmApiKeyVar = Read-Host "API key env var name (e.g. OPENAI_API_KEY, or leave blank)"
            if (-not [string]::IsNullOrWhiteSpace($llmApiKeyVar)) {
                $llmApiKeyVal = Read-Host "Value for $llmApiKeyVar"
            }
        }
        default {
            Write-Err "Invalid choice '$llmChoice'. Run .\start.ps1 again."
            exit 1
        }
    }

    # ?? Step 2: Embedding model ???????????????????????????????????????????????
    $embedProvider  = "openai_compat"
    $embedModel     = "nomic-embed-text"
    $embedBaseUrl   = "http://localhost:11434/v1"
    $embedApiKey    = "none"
    $embedDimension = "768"

    if (-not $useOllama) {
        Write-Info ""
        Write-Info "Which embedding model should MemoryWeave use?"
        Write-Info ""
        Write-Info "  1) Ollama nomic-embed-text (still needs local Ollama running)"
        Write-Info "  2) sentence-transformers BAAI/bge-small-en-v1.5 (no Ollama, runs in-process, slower)"
        Write-Info "  3) OpenAI text-embedding-3-small (requires OPENAI_API_KEY)"
        Write-Info ""
        $embedChoice = Read-Host "Choice [1]"
        if ([string]::IsNullOrWhiteSpace($embedChoice)) { $embedChoice = "1" }

        switch ($embedChoice) {
            "1" {
                # defaults already set above
            }
            "2" {
                $embedProvider  = "sentence_transformers"
                $embedModel     = "BAAI/bge-small-en-v1.5"
                $embedBaseUrl   = ""
                $embedApiKey    = "none"
                $embedDimension = "384"
            }
            "3" {
                $embedProvider  = "openai_compat"
                $embedModel     = "text-embedding-3-small"
                $embedBaseUrl   = "https://api.openai.com/v1"
                $embedDimension = "1536"
                if ($llmApiKeyVar -eq "OPENAI_API_KEY" -and -not [string]::IsNullOrWhiteSpace($llmApiKeyVal)) {
                    $embedApiKey = $llmApiKeyVal
                } else {
                    Write-Warn ""
                    Write-Warn "This key will be stored in plaintext in .env — do not commit that file."
                    $embedApiKey = Read-Host "OpenAI API key for embeddings (sk-...)"
                }
            }
            default {
                Write-Err "Invalid choice '$embedChoice'. Run .\start.ps1 again."
                exit 1
            }
        }
    }

    # ?? Step 3: MemoryWeave admin API key ?????????????????????????????????????
    $defaultMwKey = New-Token "mw"
    Write-Info ""
    Write-Info "Set an admin API key for MemoryWeave."
    Write-Info "This is the key you'll use in Claude Desktop / MCP clients to"
    Write-Info "authenticate with MemoryWeave."
    Write-Info ""
    $mwApiKey = Read-Host "Admin API key [$defaultMwKey]"
    if ([string]::IsNullOrWhiteSpace($mwApiKey)) { $mwApiKey = $defaultMwKey }

    # ?? Write .env ????????????????????????????????????????????????????????????
    Write-Info ""
    Write-Info "Writing .env ..."
    Copy-Item .env.example .env -Force

    Set-EnvValue "MEMORYWEAVE_PIPELINE_LLM__MODEL"   $llmModel
    Set-EnvValue "MEMORYWEAVE_PIPELINE_LLM__API_BASE" $llmApiBase
    Set-EnvValue "MEMORYWEAVE_EMBEDDING__PROVIDER"    $embedProvider
    Set-EnvValue "MEMORYWEAVE_EMBEDDING__MODEL"       $embedModel
    Set-EnvValue "MEMORYWEAVE_EMBEDDING__BASE_URL"    $embedBaseUrl
    Set-EnvValue "MEMORYWEAVE_EMBEDDING__API_KEY"     $embedApiKey
    Set-EnvValue "MEMORYWEAVE_EMBEDDING__DIMENSION"   $embedDimension
    Set-EnvValue "MEMORYWEAVE_AUTH__MODE"             "api_key"
    Set-EnvValue "MEMORYWEAVE_AUTH__API_KEYS"         $mwApiKey

    if (-not [string]::IsNullOrWhiteSpace($llmApiKeyVar) -and -not [string]::IsNullOrWhiteSpace($llmApiKeyVal)) {
        Set-EnvValue $llmApiKeyVar $llmApiKeyVal
    }

    # Persist the docker-ollama choice so re-runs without the wizard stay consistent
    $ollamaDockerVal = if ($useOllamaDocker) { "true" } else { "false" }
    Set-EnvValue "MEMORYWEAVE_OLLAMA_DOCKER" $ollamaDockerVal

    Write-Info ""
    Write-Success "?????????????????????????????????????????????????????????"
    Write-Success ".env written. Summary of what was set:"
    Write-Info ""
    Write-Info "  LLM model:        $llmModel"
    if (-not [string]::IsNullOrWhiteSpace($llmApiBase)) {
        Write-Info "  LLM API base:     $llmApiBase"
    }
    if (-not [string]::IsNullOrWhiteSpace($llmApiKeyVar)) {
        Write-Info "  LLM key var:      ${llmApiKeyVar}=<set>"
    }
    Write-Info "  Embedding model:  $embedModel (provider: $embedProvider)"
    Write-Info "  Auth mode:        api_key"
    Write-Info "  MemoryWeave key:  $mwApiKey"
    Write-Info ""
    Write-Warn "  Reminder: .env contains secrets — do not commit it to version control."
    Write-Success "?????????????????????????????????????????????????????????"

} else {
    Write-Info ""
    Write-Info ".env already exists — skipping setup wizard."
}

# ?? Determine compose profiles ????????????????????????????????????????????????
$profiles = @("db", "app")

# Include the llm profile only when the user explicitly chose Docker-managed Ollama.
# The wizard writes MEMORYWEAVE_OLLAMA_DOCKER=true/false to .env so re-runs stay consistent.
$ollamaDockerInEnv = ""
if (Test-Path ".env") {
    $sentinel = Select-String -Path ".env" -Pattern "^MEMORYWEAVE_OLLAMA_DOCKER=" | Select-Object -First 1
    if ($sentinel) {
        $ollamaDockerInEnv = $sentinel.Line -replace "^MEMORYWEAVE_OLLAMA_DOCKER=", ""
    }
}

if ($useOllamaDocker -or $ollamaDockerInEnv -eq "true") {
    $profiles += "llm"
}

$profileFlags = ($profiles | ForEach-Object { "--profile $_" }) -join " "

# ?? Launch ????????????????????????????????????????????????????????????????????
Write-Info ""
Write-Info "Starting MemoryWeave with profiles: $($profiles -join ', ')"
Write-Info "Running: docker compose $profileFlags up -d --build"
Write-Info ""

$composeArgs = ($profiles | ForEach-Object { "--profile", $_ }) + @("up", "-d", "--build")
docker compose @composeArgs
$composeExit = $LASTEXITCODE

if ($composeExit -ne 0) {
    Write-Err ""
    Write-Err "docker compose exited with code $composeExit. Last 40 log lines:"
    Write-Err "?????????????????????????????????????????????????????????"
    docker compose logs --tail=40
    Write-Err "?????????????????????????????????????????????????????????"
    Write-Err ""
    Write-Err "Something went wrong. Check the logs above or run:"
    Write-Err "  docker compose logs -f"
    exit $composeExit
}

# ?? Read the final API key from .env for the success message ?????????????????
$finalMwKey = ""
if (Test-Path ".env") {
    $keyLine = Select-String -Path ".env" -Pattern "^MEMORYWEAVE_AUTH__API_KEYS=" | Select-Object -First 1
    if ($keyLine) {
        $finalMwKey = $keyLine.Line -replace "^MEMORYWEAVE_AUTH__API_KEYS=", ""
    }
}

# ?? Success ???????????????????????????????????????????????????????????????????
Write-Info ""
Write-Success "? MemoryWeave is running!"
Write-Info ""
Write-Info "  API:  http://localhost:8005"
Write-Info "  UI:   http://localhost:5173"
Write-Info "  Docs: http://localhost:8005/docs"
if ($profiles -contains "llm") {
    Write-Info "  Ollama: http://localhost:11434"
}
Write-Info ""
Write-Info "MCP config for Claude Desktop / Claude Code:"
Write-Info "  Use the file: .mcp.json  (already in this directory)"
if (-not [string]::IsNullOrWhiteSpace($finalMwKey)) {
    Write-Info "  API key: $finalMwKey"
}
Write-Info ""
Write-Info "To stop:                 docker compose down"
Write-Info "To restart (no rebuild): docker compose $profileFlags up -d"
Write-Info "To view logs:            docker compose logs -f memoryweave"
Write-Info ""
